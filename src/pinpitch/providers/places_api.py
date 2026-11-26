"""Official Google Maps Places API (New v1) provider.

Uses `POST https://places.googleapis.com/v1/places:searchText` with a minimal
FieldMask to avoid unnecessary per-place detail calls and support pagination.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import httpx

from pinpitch.providers.base import BaseMapProvider, MapPlace, ProviderError

logger = logging.getLogger(__name__)

PLACES_TEXT_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELD_MASK = ",".join(
    [
        "places.id",
        "places.displayName",
        "places.primaryTypeDisplayName",
        "places.formattedAddress",
        "places.internationalPhoneNumber",
        "places.nationalPhoneNumber",
        "places.websiteUri",
        "places.rating",
        "places.userRatingCount",
        "places.location",
        "nextPageToken",
    ]
)


class GooglePlacesProvider(BaseMapProvider):
    """Fetches business listings via the official Google Places API (New v1)."""

    name = "places_api"

    def __init__(self, api_key: str, client: httpx.Client | None = None):
        self.api_key = (api_key or "").strip()
        self._injected_client = client

    def search(
        self,
        query: str,
        location: str = "",
        lat: float | None = None,
        lng: float | None = None,
        radius_km: float = 10.0,
        limit: int = 20,
        stop_event: threading.Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> Iterator[MapPlace]:
        if not self.api_key:
            raise ProviderError(
                "GOOGLE_MAPS_API_KEY is not configured. Add it in Settings / .env or switch source to Playwright."
            )

        text_query = query.strip()
        if location.strip() and location.strip().lower() not in text_query.lower():
            text_query = f"{text_query} in {location.strip()}"

        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": self.api_key,
            "X-Goog-FieldMask": PLACES_FIELD_MASK,
        }

        collected = 0
        page_token: str | None = None
        page_num = 0

        client = self._injected_client or httpx.Client(timeout=20.0)
        should_close = self._injected_client is None

        try:
            while collected < limit:
                if stop_event and stop_event.is_set():
                    break

                page_num += 1
                page_size = min(20, limit - collected)
                payload: dict[str, Any] = {
                    "textQuery": text_query,
                    "pageSize": page_size,
                    "languageCode": "en",
                }
                if lat is not None and lng is not None:
                    payload["locationBias"] = {
                        "circle": {
                            "center": {"latitude": float(lat), "longitude": float(lng)},
                            "radius": float(min(max(radius_km * 1000.0, 500.0), 50000.0)),
                        }
                    }
                if page_token:
                    payload["pageToken"] = page_token

                if on_status:
                    on_status(f"Querying Google Places API (page {page_num}) for '{text_query}'...")

                try:
                    resp = client.post(PLACES_TEXT_SEARCH_URL, headers=headers, json=payload)
                except httpx.HTTPError as exc:
                    raise ProviderError(f"Google Places API network error: {exc}") from exc

                if resp.status_code != 200:
                    detail = self._extract_error_message(resp)
                    raise ProviderError(f"Google Places API error ({resp.status_code}): {detail}")

                data = resp.json()
                places = data.get("places") or []
                if not places:
                    break

                for raw in places:
                    if collected >= limit or (stop_event and stop_event.is_set()):
                        break
                    place = self._parse_place(raw)
                    if place:
                        collected += 1
                        yield place

                page_token = data.get("nextPageToken")
                if not page_token or collected >= limit:
                    break

                # Google Places nextPageToken benefits from a short settle delay
                if self._injected_client is None:
                    time.sleep(0.5)
        finally:
            if should_close:
                client.close()

    @staticmethod
    def _parse_place(raw: dict[str, Any]) -> MapPlace | None:
        display_name = raw.get("displayName") or {}
        name = (display_name.get("text") or "").strip()
        if not name:
            return None

        primary_type = raw.get("primaryTypeDisplayName") or {}
        loc = raw.get("location") or {}
        rating_val = raw.get("rating")

        return MapPlace(
            place_id=str(raw.get("id") or ""),
            source="places_api",
            name=name,
            category=str(primary_type.get("text") or "").strip(),
            address=str(raw.get("formattedAddress") or "").strip(),
            phone=str(
                raw.get("internationalPhoneNumber") or raw.get("nationalPhoneNumber") or ""
            ).strip(),
            website=str(raw.get("websiteUri") or "").strip(),
            rating=f"{rating_val:.1f}" if isinstance(rating_val, (int, float)) else "",
            reviews_count=int(raw.get("userRatingCount") or 0),
            latitude=float(loc.get("latitude") or 0.0),
            longitude=float(loc.get("longitude") or 0.0),
        )

    @staticmethod
    def _extract_error_message(resp: httpx.Response) -> str:
        try:
            body = resp.json()
            err = body.get("error") or {}
            msg = err.get("message") or resp.text
            return str(msg)[:240]
        except Exception:
            return resp.text[:240]
