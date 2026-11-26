"""FastAPI application and Server-Sent Events (SSE) endpoint for PinPitch."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pinpitch import __version__
from pinpitch.ai import AIEngine
from pinpitch.config import AppConfig
from pinpitch.models import (
    AITestRequest,
    BatchActionRequest,
    LeadUpdateRequest,
    ScoutRequest,
    SettingsUpdateRequest,
)
from pinpitch.pipeline import PinPitchPipeline
from pinpitch.presets import get_preset_by_id, load_presets
from pinpitch.providers import PlaywrightMapsProvider, geocode_location
from pinpitch.storage import Storage

WEB_DIR = Path(__file__).parent / "web"


def create_app(base_dir: Path | None = None) -> FastAPI:
    config = AppConfig.load(base_dir)
    storage = Storage(config.db_path)
    ai_engine = AIEngine(config)
    pipeline = PinPitchPipeline(config, storage, ai_engine)

    app = FastAPI(
        title="PinPitch API",
        description="Drop a pin, craft a pitch. Google Maps lead extractor & AI cold email drafter.",
        version=__version__,
    )

    app.state.config = config
    app.state.storage = storage
    app.state.ai_engine = ai_engine
    app.state.pipeline = pipeline

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html")

    @app.get("/api/bootstrap")
    async def bootstrap() -> dict[str, Any]:
        presets = load_presets(config.presets_dir)
        active_preset_id = storage.get_preference("active_preset") or ""
        return {
            "version": __version__,
            "config": config.to_public_dict(),
            "playwright_available": PlaywrightMapsProvider.is_available(),
            "offer_profile": storage.get_offer_profile().model_dump(),
            "presets": presets,
            "active_preset": active_preset_id,
            "stats": storage.get_stats(),
            "leads": storage.list_leads(),
            "run_state": pipeline.get_run_state(),
        }

    @app.get("/api/events")
    async def sse_events() -> StreamingResponse:
        loop = asyncio.get_running_loop()
        queue = pipeline.bus.subscribe(loop)

        async def event_generator():
            try:
                init_payload = json.dumps(
                    {
                        "event": "init",
                        "data": {
                            "run_state": pipeline.get_run_state(),
                            "stats": storage.get_stats(),
                        },
                    }
                )
                yield f"data: {init_payload}\n\n"
                while True:
                    try:
                        msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                pipeline.bus.unsubscribe(queue)

        return StreamingResponse(
            event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    @app.get("/api/geocode")
    async def geocode(q: str = Query(..., min_length=1)) -> dict[str, Any]:
        res = await asyncio.to_thread(geocode_location, q)
        if not res:
            raise HTTPException(status_code=404, detail=f"Could not geocode '{q}'")
        lat, lng, display_name = res
        return {"lat": lat, "lng": lng, "display_name": display_name}

    @app.get("/api/leads")
    async def list_leads(
        status: str = "",
        search: str = "",
        has_email: bool = False,
    ) -> dict[str, Any]:
        return {
            "leads": storage.list_leads(status=status, search=search, has_email=has_email),
            "stats": storage.get_stats(),
        }

    @app.post("/api/scout/start")
    async def start_scout(req: ScoutRequest) -> dict[str, Any]:
        started = pipeline.start_scout_async(req)
        if not started:
            raise HTTPException(status_code=409, detail="A pipeline job is already running.")
        return {"ok": True, "run_state": pipeline.get_run_state()}

    @app.post("/api/scout/stop")
    async def stop_scout() -> dict[str, Any]:
        pipeline.stop()
        return {"ok": True}

    @app.post("/api/leads/batch")
    async def batch_process(req: BatchActionRequest) -> dict[str, Any]:
        ids = req.lead_ids
        if not ids:
            all_leads = storage.list_leads()
            ids = [
                item["id"]
                for item in all_leads
                if (req.crawl_websites and not item.get("site_crawled"))
                or (req.draft_emails and not item.get("email_body"))
            ]
        if not ids:
            return {"ok": True, "message": "No pending leads to process.", "count": 0}
        started = pipeline.start_batch_async(
            lead_ids=ids,
            crawl_websites=req.crawl_websites,
            draft_emails=req.draft_emails,
        )
        if not started:
            raise HTTPException(status_code=409, detail="A pipeline job is already running.")
        return {"ok": True, "count": len(ids)}

    @app.post("/api/leads/{lead_id}/process")
    async def process_single_lead(
        lead_id: int,
        crawl_website: bool = True,
        draft_email: bool = True,
    ) -> dict[str, Any]:
        lead = storage.get_lead(lead_id)
        if not lead:
            raise HTTPException(status_code=404, detail="Lead not found")
        updated = await asyncio.to_thread(
            pipeline.process_lead,
            lead_id,
            crawl_website,
            draft_email,
        )
        return {"ok": True, "lead": updated}

    @app.patch("/api/leads/{lead_id}")
    async def update_lead(lead_id: int, req: LeadUpdateRequest) -> dict[str, Any]:
        updates = req.model_dump(exclude_none=True)
        if updates.get("email_body"):
            updates["status"] = "drafted"
        updated = storage.update_lead(lead_id, updates)
        if not updated:
            raise HTTPException(status_code=404, detail="Lead not found")
        pipeline.bus.publish("lead_updated", updated)
        pipeline.bus.publish("stats", storage.get_stats())
        return {"ok": True, "lead": updated}

    @app.delete("/api/leads")
    async def delete_leads(ids: str = "") -> dict[str, Any]:
        lead_ids = [int(x) for x in ids.split(",") if x.strip().isdigit()] if ids else None
        deleted = storage.delete_leads(lead_ids)
        pipeline.bus.publish("stats", storage.get_stats())
        return {"ok": True, "deleted": deleted}

    @app.post("/api/settings")
    async def update_settings(req: SettingsUpdateRequest) -> dict[str, Any]:
        env_updates: dict[str, str | None] = {}
        if req.google_maps_api_key is not None:
            env_updates["GOOGLE_MAPS_API_KEY"] = req.google_maps_api_key
        if req.llm_provider is not None:
            env_updates["LLM_PROVIDER"] = req.llm_provider
        if req.llm_api_key is not None:
            env_updates["LLM_API_KEY"] = req.llm_api_key
        if req.llm_model is not None:
            env_updates["LLM_MODEL"] = req.llm_model
        if req.llm_base_url is not None:
            env_updates["LLM_BASE_URL"] = req.llm_base_url

        if env_updates:
            config.save_env_settings(env_updates)

        if req.offer_profile is not None:
            storage.save_offer_profile(req.offer_profile)

        if req.active_preset is not None:
            storage.set_preference("active_preset", req.active_preset)
            if req.active_preset and req.offer_profile is None:
                pack = get_preset_by_id(config.presets_dir, req.active_preset)
                if pack and isinstance(pack.get("offer_template"), dict):
                    from pinpitch.models import OfferProfile

                    storage.save_offer_profile(OfferProfile.model_validate(pack["offer_template"]))

        return {
            "ok": True,
            "config": config.to_public_dict(),
            "offer_profile": storage.get_offer_profile().model_dump(),
            "active_preset": storage.get_preference("active_preset") or "",
        }

    @app.post("/api/ai/test")
    async def test_ai(req: AITestRequest) -> dict[str, Any]:
        return await asyncio.to_thread(
            ai_engine.test_connection,
            req.llm_provider,
            req.llm_api_key,
            req.llm_model,
            req.llm_base_url,
        )

    @app.get("/api/export/csv")
    async def export_csv() -> Response:
        csv_data = "\ufeff" + storage.export_csv()
        return Response(
            content=csv_data.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="pinpitch_leads.csv"'},
        )

    @app.get("/api/export/json")
    async def export_json() -> PlainTextResponse:
        return PlainTextResponse(
            content=storage.export_json(),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="pinpitch_leads.json"'},
        )

    return app
