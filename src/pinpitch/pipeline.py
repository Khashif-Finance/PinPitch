"""Pipeline orchestrator connecting map providers, website enricher, AI drafter, and SSE event bus."""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
from typing import Any

from pinpitch.ai import AIEngine
from pinpitch.config import AppConfig
from pinpitch.enricher import SharedPlaywrightRenderer, WebsiteEnricher
from pinpitch.models import ScoutRequest
from pinpitch.presets import get_preset_by_id
from pinpitch.providers import (
    BaseMapProvider,
    GooglePlacesProvider,
    PlaywrightMapsProvider,
    ProviderError,
    geocode_location,
)
from pinpitch.storage import Storage

logger = logging.getLogger(__name__)


class EventBus:
    """Thread-safe pub/sub bus delivering real-time JSON events to async SSE subscribers."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append((loop, queue))
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers = [(lp, q) for lp, q in self._subscribers if q is not queue]

    def publish(self, event: str, data: dict[str, Any]) -> None:
        payload = {"event": event, "data": data}
        with self._lock:
            subs = list(self._subscribers)
        for loop, queue in subs:
            try:
                loop.call_soon_threadsafe(self._put_nowait_safe, queue, payload)
            except Exception:
                pass

    @staticmethod
    def _put_nowait_safe(queue: asyncio.Queue[dict[str, Any]], item: dict[str, Any]) -> None:
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass


class PinPitchPipeline:
    """Orchestrates the 2-step Scout & Enrich -> AI Draft workflow."""

    def __init__(self, config: AppConfig, storage: Storage, ai_engine: AIEngine):
        self.config = config
        self.storage = storage
        self.ai = ai_engine
        self.bus = EventBus()

        self._stop_event = threading.Event()
        self._run_lock = threading.Lock()
        self.is_running = False
        self.status_message = "Ready"
        self.progress = 0.0
        self.last_error = ""
        self.run_stats = {"scouted": 0, "enriched": 0, "drafted": 0}

    def get_run_state(self) -> dict[str, Any]:
        return {
            "is_running": self.is_running,
            "status": self.status_message,
            "progress": self.progress,
            "last_error": self.last_error,
            "run_stats": dict(self.run_stats),
        }

    def _emit_status(self, msg: str, progress: float | None = None, error: str = "") -> None:
        self.status_message = msg
        if progress is not None:
            self.progress = round(float(progress), 1)
        if error:
            self.last_error = error
        self.bus.publish("status", self.get_run_state())

    def stop(self) -> None:
        self._stop_event.set()
        self._emit_status("Stopping...")

    def _build_provider(self, req: ScoutRequest) -> BaseMapProvider:
        if req.source == "places_api":
            return GooglePlacesProvider(api_key=self.config.google_maps_api_key)
        return PlaywrightMapsProvider(headless=req.headless)

    def _get_domain_terms(self, preset_id: str = "") -> list[str]:
        active = preset_id or (self.storage.get_preference("active_preset") or "")
        pack = get_preset_by_id(self.config.presets_dir, active)
        if pack and isinstance(pack.get("domain_terms"), list):
            return [str(t) for t in pack["domain_terms"]]
        return []

    def process_lead(
        self,
        lead_id: int,
        crawl_website: bool = True,
        draft_email: bool = True,
        domain_terms: list[str] | None = None,
        renderer: SharedPlaywrightRenderer | None = None,
    ) -> dict[str, Any] | None:
        """Enrich a single lead's website and/or generate its AI email draft."""
        lead = self.storage.get_lead(lead_id)
        if not lead:
            return None

        terms = domain_terms if domain_terms is not None else self._get_domain_terms()

        if crawl_website and not self._stop_event.is_set():
            website = (lead.get("website") or "").strip()
            if website:
                self._emit_status(f"Crawling {lead['name']} website...")
                enricher = WebsiteEnricher(domain_terms=terms, renderer=renderer)
                crawled = enricher.crawl(website)
                updates = {k: v for k, v in crawled.items() if v}
                updates["site_crawled"] = 1
                if lead.get("status") == "scouted":
                    updates["status"] = "enriched"
                lead = self.storage.update_lead(lead_id, updates) or lead
                self.run_stats["enriched"] += 1
            else:
                lead = self.storage.update_lead(lead_id, {"site_crawled": 1}) or lead
            self.bus.publish("lead_updated", lead)
            self.bus.publish("stats", self.storage.get_stats())

        if draft_email and not self._stop_event.is_set():
            self._emit_status(f"Drafting pitch for {lead['name']}...")
            offer = self.storage.get_offer_profile()
            ai_result = self.ai.draft_email(lead, offer)
            ai_result["status"] = "drafted"
            lead = self.storage.update_lead(lead_id, ai_result) or lead
            self.run_stats["drafted"] += 1
            self.bus.publish("lead_updated", lead)
            self.bus.publish("stats", self.storage.get_stats())

        return lead

    def start_scout_async(self, req: ScoutRequest) -> bool:
        with self._run_lock:
            if self.is_running:
                return False
            self.is_running = True
            self._stop_event.clear()
            self.last_error = ""
            self.run_stats = {"scouted": 0, "enriched": 0, "drafted": 0}

        threading.Thread(target=self._run_scout, args=(req,), daemon=True).start()
        return True

    def run_scout_sync(self, req: ScoutRequest) -> list[dict[str, Any]]:
        """Blocking execution path used by the CLI."""
        with self._run_lock:
            self.is_running = True
            self._stop_event.clear()
            self.last_error = ""
            self.run_stats = {"scouted": 0, "enriched": 0, "drafted": 0}
        return self._run_scout(req)

    def _run_scout(self, req: ScoutRequest) -> list[dict[str, Any]]:
        collected_leads: list[dict[str, Any]] = []
        renderer = SharedPlaywrightRenderer() if req.crawl_websites else None
        domain_terms = self._get_domain_terms(req.preset_id)

        try:
            lat, lng = req.lat, req.lng
            loc_label = req.location.strip()
            if (lat is None or lng is None) and loc_label:
                self._emit_status(f"Geocoding '{loc_label}'...", 3.0)
                geo = geocode_location(loc_label)
                if geo:
                    lat, lng, _ = geo

            provider = self._build_provider(req)
            self._emit_status(f"Starting {provider.name} search for '{req.query}'...", 5.0)

            with concurrent.futures.ThreadPoolExecutor(max_workers=req.workers) as pool:
                futures: list[concurrent.futures.Future[Any]] = []
                for place in provider.search(
                    query=req.query,
                    location=loc_label,
                    lat=lat,
                    lng=lng,
                    radius_km=req.radius_km,
                    limit=req.limit,
                    stop_event=self._stop_event,
                    on_status=lambda s: self._emit_status(s),
                ):
                    if self._stop_event.is_set():
                        break

                    saved = self.storage.upsert_lead(
                        {
                            "source": place.source,
                            "place_id": place.place_id,
                            "name": place.name,
                            "category": place.category,
                            "query": req.query,
                            "location_label": loc_label,
                            "address": place.address,
                            "phone": place.phone,
                            "website": place.website,
                            "rating": place.rating,
                            "reviews_count": place.reviews_count,
                            "latitude": place.latitude,
                            "longitude": place.longitude,
                        }
                    )
                    collected_leads.append(saved)
                    self.run_stats["scouted"] += 1
                    pct = min(85.0, (self.run_stats["scouted"] / max(1, req.limit)) * 80.0 + 5.0)
                    self._emit_status(
                        f"[{self.run_stats['scouted']}/{req.limit}] Found {saved['name']}", pct
                    )
                    self.bus.publish("lead_created", saved)
                    self.bus.publish("stats", self.storage.get_stats())

                    if req.crawl_websites or req.draft_emails:
                        futures.append(
                            pool.submit(
                                self.process_lead,
                                saved["id"],
                                req.crawl_websites,
                                req.draft_emails,
                                domain_terms,
                                renderer,
                            )
                        )

                if futures and not self._stop_event.is_set():
                    self._emit_status("Finishing website enrichment & AI email drafts...", 90.0)
                    for idx, fut in enumerate(concurrent.futures.as_completed(futures), start=1):
                        if self._stop_event.is_set():
                            break
                        try:
                            updated = fut.result(timeout=60)
                            if updated:
                                for i, item in enumerate(collected_leads):
                                    if item["id"] == updated["id"]:
                                        collected_leads[i] = updated
                                        break
                        except Exception as exc:
                            logger.warning("Enrichment worker error: %s", exc)
                        self._emit_status(
                            f"Processed {idx}/{len(futures)} leads...",
                            90.0 + (idx / max(1, len(futures))) * 9.0,
                        )

            self._emit_status(
                f"Done — {self.run_stats['scouted']} found, {self.run_stats['enriched']} crawled, "
                f"{self.run_stats['drafted']} drafted.",
                100.0,
            )
        except ProviderError as exc:
            logger.error("Provider error: %s", exc)
            self._emit_status(str(exc), 100.0, error=str(exc))
            self.bus.publish("error", {"message": str(exc)})
        except Exception as exc:
            logger.exception("Unexpected pipeline error")
            self._emit_status(f"Error: {exc}", 100.0, error=str(exc))
            self.bus.publish("error", {"message": str(exc)})
        finally:
            if renderer is not None:
                renderer.close()
            self.is_running = False
            self.bus.publish("status", self.get_run_state())

        return collected_leads

    def start_batch_async(
        self,
        lead_ids: list[int],
        crawl_websites: bool = True,
        draft_emails: bool = True,
    ) -> bool:
        with self._run_lock:
            if self.is_running:
                return False
            self.is_running = True
            self._stop_event.clear()
            self.last_error = ""
            self.run_stats = {"scouted": 0, "enriched": 0, "drafted": 0}

        def _worker() -> None:
            renderer = SharedPlaywrightRenderer() if crawl_websites else None
            terms = self._get_domain_terms()
            try:
                total = len(lead_ids)
                for idx, lid in enumerate(lead_ids, start=1):
                    if self._stop_event.is_set():
                        break
                    self._emit_status(
                        f"Processing lead {idx}/{total}...",
                        ((idx - 1) / max(1, total)) * 100.0,
                    )
                    self.process_lead(
                        lid,
                        crawl_website=crawl_websites,
                        draft_email=draft_emails,
                        domain_terms=terms,
                        renderer=renderer,
                    )
                self._emit_status(f"Completed batch processing for {total} leads.", 100.0)
            finally:
                if renderer is not None:
                    renderer.close()
                self.is_running = False
                self.bus.publish("status", self.get_run_state())

        threading.Thread(target=_worker, daemon=True).start()
        return True
