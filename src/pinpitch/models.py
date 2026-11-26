"""Pydantic data models for PinPitch API, storage, and providers."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MapSource = Literal["places_api", "playwright"]
LeadStatus = Literal["scouted", "enriched", "drafted"]


class OfferProfile(BaseModel):
    company_name: str = "Your Company"
    sender_name: str = "Your Name"
    sender_role: str = "Founder"
    product_name: str = "B2B Product or Service"
    value_proposition: str = (
        "Explain the measurable problem you solve, who you help, and why prospects care."
    )
    call_to_action: str = "Open to a quick 10-minute chat this week?"
    tone: str = "Concise, direct, peer-to-peer B2B"
    extra_instructions: str = ""


class Lead(BaseModel):
    id: int
    dedup_key: str
    source: str = "places_api"
    place_id: str = ""
    name: str
    category: str = ""
    query: str = ""
    location_label: str = ""
    address: str = ""
    phone: str = ""
    email: str = ""
    website: str = ""
    socials: str = ""
    rating: str = ""
    reviews_count: int = 0
    latitude: float = 0.0
    longitude: float = 0.0
    site_title: str = ""
    site_summary: str = ""
    offerings: str = ""
    signals: str = ""
    site_crawled: int = 0
    ai_summary: str = ""
    ai_fit_score: int = 0
    ai_angle: str = ""
    email_subject: str = ""
    email_body: str = ""
    ai_provider: str = ""
    status: str = "scouted"
    created_at: str = ""
    updated_at: str = ""


class ScoutRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=200)
    location: str = Field(default="", max_length=200)
    lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    lng: float | None = Field(default=None, ge=-180.0, le=180.0)
    radius_km: float = Field(default=10.0, ge=0.5, le=50.0)
    limit: int = Field(default=20, ge=1, le=200)
    source: MapSource = "places_api"
    headless: bool = True
    crawl_websites: bool = True
    draft_emails: bool = True
    workers: int = Field(default=4, ge=1, le=8)
    preset_id: str = ""


class LeadUpdateRequest(BaseModel):
    email: str | None = None
    phone: str | None = None
    email_subject: str | None = None
    email_body: str | None = None


class BatchActionRequest(BaseModel):
    lead_ids: list[int] = Field(default_factory=list)
    crawl_websites: bool = True
    draft_emails: bool = True


class SettingsUpdateRequest(BaseModel):
    google_maps_api_key: str | None = None
    llm_provider: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None
    offer_profile: OfferProfile | None = None
    active_preset: str | None = None


class AITestRequest(BaseModel):
    llm_provider: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None
