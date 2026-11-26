"""Abstract base interface for Google Maps lead providers and geocoding helper."""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    """Raised when a map provider fails due to configuration, auth, quota, or missing extras."""


@dataclass
class MapPlace:
    name: str
    source: str
    place_id: str = ""
    category: str = ""
    address: str = ""
    phone: str = ""
    website: str = ""
    rating: str = ""
    reviews_count: int = 0
    latitude: float = 0.0
    longitude: float = 0.0


class BaseMapProvider(ABC):
    """Common contract for both Google Places API and Playwright scrapers."""

    name: str = "base"

    @abstractmethod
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
        """Yield MapPlace objects matching the search criteria."""


def geocode_location(location: str) -> tuple[float, float, str] | None:
    """Resolve a free-text city/area into (lat, lng, display_name) via OpenStreetMap Nominatim."""
    clean = (location or "").strip()
    if not clean:
        return None
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.get(
                "https://nominatim.openstreetmap.org/search",
                params={"q": clean, "format": "json", "limit": 1},
                headers={"User-Agent": "PinPitch/0.1 (Open-Source Local Lead Tool)"},
            )
            if resp.status_code == 200:
                items = resp.json()
                if items:
                    first = items[0]
                    return (
                        float(first["lat"]),
                        float(first["lon"]),
                        str(first.get("display_name") or clean),
                    )
    except Exception as exc:
        logger.debug("Geocoding failed for '%s': %s", clean, exc)
    return None
