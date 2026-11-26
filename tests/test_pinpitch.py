"""Automated test suite for PinPitch storage, config, SSRF safety, providers, AI drafter, and FastAPI endpoints."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from pinpitch.ai import AIEngine
from pinpitch.config import AppConfig, mask_secret
from pinpitch.enricher import WebsiteEnricher, is_safe_public_url
from pinpitch.models import OfferProfile
from pinpitch.providers.base import ProviderError
from pinpitch.providers.places_api import GooglePlacesProvider
from pinpitch.server import create_app
from pinpitch.storage import Storage


def test_mask_secret():
    assert mask_secret("") == ""
    assert mask_secret("short") == "••••••"
    assert mask_secret("gsk_1234567890abcd") == "••••abcd"


def test_config_env_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("PINPITCH_DATA_DIR", str(tmp_path / "data"))

    cfg = AppConfig.load(tmp_path)
    assert cfg.default_map_source == "playwright"

    cfg.save_env_settings(
        {
            "GOOGLE_MAPS_API_KEY": "AIzaSyTestKey9876",
            "LLM_PROVIDER": "groq",
            "LLM_API_KEY": "gsk_SecretKey5432",
        }
    )
    assert cfg.google_maps_api_key == "AIzaSyTestKey9876"
    assert cfg.default_map_source == "places_api"

    pub = cfg.to_public_dict()
    assert pub["has_google_maps_key"] is True
    assert pub["google_maps_key_hint"] == "••••9876"
    assert "AIzaSyTestKey9876" not in json.dumps(pub)


def test_storage_upsert_dedup_and_exports(tmp_path: Path):
    storage = Storage(tmp_path / "test.db")

    lead1 = storage.upsert_lead(
        {
            "place_id": "ChIJ_test_1",
            "source": "places_api",
            "name": "Apex Robotics Co",
            "category": "Manufacturer",
            "website": "https://apexrobotics.example.org",
            "address": "100 Market St, San Francisco, CA",
        }
    )
    assert lead1["id"] == 1
    assert lead1["status"] == "scouted"

    # Upserting same place_id enriches without duplicating
    lead1_updated = storage.upsert_lead(
        {
            "place_id": "ChIJ_test_1",
            "name": "Apex Robotics Co",
            "email": "sales@apexrobotics.example.org",
            "site_crawled": 1,
            "offerings": "Industrial Sensors, Actuators",
        }
    )
    assert lead1_updated["id"] == 1
    assert lead1_updated["status"] == "enriched"
    assert lead1_updated["email"] == "sales@apexrobotics.example.org"

    stats = storage.get_stats()
    assert stats["total"] == 1
    assert stats["with_email"] == 1
    assert stats["enriched"] == 1

    csv_out = storage.export_csv()
    assert "Apex Robotics Co" in csv_out
    assert "sales@apexrobotics.example.org" in csv_out

    json_out = json.loads(storage.export_json())
    assert len(json_out) == 1
    assert json_out[0]["offerings"] == "Industrial Sensors, Actuators"


def test_ssrf_url_guard():
    assert is_safe_public_url("http://127.0.0.1:8000/admin") is False
    assert is_safe_public_url("http://localhost/secret") is False
    assert is_safe_public_url("http://169.254.169.254/latest/meta-data/") is False
    assert is_safe_public_url("http://10.0.0.1/internal") is False
    assert is_safe_public_url("http://192.168.1.1/") is False
    assert is_safe_public_url("file:///etc/passwd") is False
    assert is_safe_public_url("ftp://example.com/file") is False


def test_website_enricher_extraction():
    sample_html = """
    <html>
      <head>
        <title>Precision Automation Ltd</title>
        <meta name="description" content="ISO 9001 and CE Certified industrial sensors & control systems." />
      </head>
      <body>
        <h1>Precision Industrial Sensors & Robotics</h1>
        <h2>Optical Sensors</h2>
        <h2>Linear Actuators</h2>
        <p>Contact our team at info@precision-tools.io or sales@precision-tools.io.</p>
        <a href="mailto:export@precision-tools.io">Email Export Desk</a>
        <a href="https://www.linkedin.com/company/precision-tools">LinkedIn</a>
      </body>
    </html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=sample_html, headers={"content-type": "text/html"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    enricher = WebsiteEnricher(
        domain_terms=["Optical Sensors", "Linear Actuators"],
        http_client=client,
        skip_dns_guard=True,
    )
    res = enricher.crawl("https://precision-tools.io")

    # Prioritizes export@ and sales@ ahead of info@
    emails = [e.strip() for e in res["email"].split(",")]
    assert "export@precision-tools.io" in emails
    assert "sales@precision-tools.io" in emails
    assert emails[0] in {"export@precision-tools.io", "sales@precision-tools.io"}
    assert "ISO 9001" in res["signals"]
    assert "CE Certified" in res["signals"]
    assert "Optical Sensors" in res["offerings"]
    assert "LinkedIn" in res["socials"]
    assert "Precision Automation Ltd" in res["site_title"]


def test_google_places_provider_mock():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("X-Goog-Api-Key") == "test_places_key"
        assert "places.displayName" in (request.headers.get("X-Goog-FieldMask") or "")
        return httpx.Response(
            200,
            json={
                "places": [
                    {
                        "id": "ChIJ_abc123",
                        "displayName": {"text": "Nova Dental Studio"},
                        "primaryTypeDisplayName": {"text": "Dentist"},
                        "formattedAddress": "100 Congress Ave, Austin, TX",
                        "internationalPhoneNumber": "+1 512-555-0199",
                        "websiteUri": "https://novadental.example.com",
                        "rating": 4.9,
                        "userRatingCount": 142,
                        "location": {"latitude": 30.2672, "longitude": -97.7431},
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = GooglePlacesProvider(api_key="test_places_key", client=client)
    results = list(provider.search(query="Dentist", location="Austin, TX", limit=5))

    assert len(results) == 1
    place = results[0]
    assert place.name == "Nova Dental Studio"
    assert place.place_id == "ChIJ_abc123"
    assert place.website == "https://novadental.example.com"
    assert place.rating == "4.9"
    assert place.reviews_count == 142


def test_google_places_provider_missing_key_raises():
    provider = GooglePlacesProvider(api_key="")
    with pytest.raises(ProviderError, match="GOOGLE_MAPS_API_KEY"):
        list(provider.search(query="Coffee"))


def test_ai_engine_mock_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PINPITCH_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_API_KEY", "gsk_mock_key")
    cfg = AppConfig.load(tmp_path)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "company_summary": "Manufactures precision CNC components.",
                                    "fit_score": 91,
                                    "buying_angle": "Needs custom protective packaging for freight shipments.",
                                    "email_subject": "Protective packaging for Falcon CNC shipments",
                                    "email_body": "Hi Falcon team,\n\nSaw your CNC catalog...",
                                }
                            )
                        }
                    }
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    engine = AIEngine(cfg, http_client=client)
    offer = OfferProfile(company_name="PackCo", product_name="Protective Foam Packaging")
    draft = engine.draft_email({"name": "Falcon CNC", "offerings": "CNC Components"}, offer)

    assert draft["ai_fit_score"] == 91
    assert "Protective packaging" in draft["email_subject"]
    assert draft["ai_provider"].startswith("groq/")


def test_fastapi_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PINPITCH_DATA_DIR", str(tmp_path / "data"))
    app = create_app(tmp_path)
    client = TestClient(app)

    # Bootstrap
    res = client.get("/api/bootstrap")
    assert res.status_code == 200
    body = res.json()
    assert body["version"] == "0.1.0"
    assert body["stats"]["total"] == 0

    # Insert a lead & patch via API
    lead = app.state.storage.upsert_lead(
        {"name": "Test Roasters", "email": "hello@roasters.example.com"}
    )
    patch_res = client.patch(
        f"/api/leads/{lead['id']}",
        json={"email_subject": "Custom Subject", "email_body": "Custom Body"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["lead"]["status"] == "drafted"

    # Export CSV & JSON
    csv_res = client.get("/api/export/csv")
    assert csv_res.status_code == 200
    assert "Test Roasters" in csv_res.text

    json_res = client.get("/api/export/json")
    assert json_res.status_code == 200
    assert len(json_res.json()) == 1

    # Delete leads
    del_res = client.delete("/api/leads")
    assert del_res.status_code == 200
    assert app.state.storage.get_stats()["total"] == 0
