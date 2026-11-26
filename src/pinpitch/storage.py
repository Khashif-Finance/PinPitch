"""Thread-safe SQLite storage for PinPitch leads and non-secret app preferences."""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pinpitch.models import OfferProfile


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class Storage:
    """Manages leads and non-sensitive settings in SQLite."""

    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS leads (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        dedup_key TEXT UNIQUE NOT NULL,
                        source TEXT DEFAULT 'places_api',
                        place_id TEXT DEFAULT '',
                        name TEXT NOT NULL,
                        category TEXT DEFAULT '',
                        query TEXT DEFAULT '',
                        location_label TEXT DEFAULT '',
                        address TEXT DEFAULT '',
                        phone TEXT DEFAULT '',
                        email TEXT DEFAULT '',
                        website TEXT DEFAULT '',
                        socials TEXT DEFAULT '',
                        rating TEXT DEFAULT '',
                        reviews_count INTEGER DEFAULT 0,
                        latitude REAL DEFAULT 0.0,
                        longitude REAL DEFAULT 0.0,
                        site_title TEXT DEFAULT '',
                        site_summary TEXT DEFAULT '',
                        offerings TEXT DEFAULT '',
                        signals TEXT DEFAULT '',
                        site_crawled INTEGER DEFAULT 0,
                        ai_summary TEXT DEFAULT '',
                        ai_fit_score INTEGER DEFAULT 0,
                        ai_angle TEXT DEFAULT '',
                        email_subject TEXT DEFAULT '',
                        email_body TEXT DEFAULT '',
                        ai_provider TEXT DEFAULT '',
                        status TEXT DEFAULT 'scouted',
                        created_at TEXT DEFAULT '',
                        updated_at TEXT DEFAULT ''
                    );

                    CREATE INDEX IF NOT EXISTS idx_leads_status ON leads(status);
                    CREATE INDEX IF NOT EXISTS idx_leads_updated ON leads(updated_at);

                    CREATE TABLE IF NOT EXISTS preferences (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL
                    );
                    """
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def make_dedup_key(
        name: str,
        place_id: str = "",
        website: str = "",
        address: str = "",
    ) -> str:
        if place_id:
            return f"pid:{place_id.strip()}"
        clean_name = re.sub(r"[^a-z0-9]", "", (name or "").lower())
        clean_domain = (
            re.sub(r"^https?://(www\.)?", "", (website or "").lower()).split("/")[0].strip()
        )
        if clean_name and clean_domain:
            return f"nd:{clean_name}:{clean_domain}"
        if clean_name:
            clean_addr = re.sub(r"[^a-z0-9]", "", (address or "").lower())[:24]
            return f"na:{clean_name}:{clean_addr}" if clean_addr else f"n:{clean_name}"
        return f"raw:{_utc_now()}"

    def upsert_lead(self, data: dict[str, Any]) -> dict[str, Any]:
        name = (data.get("name") or "").strip()
        if not name:
            raise ValueError("Lead name is required")

        dedup_key = data.get("dedup_key") or self.make_dedup_key(
            name=name,
            place_id=str(data.get("place_id") or ""),
            website=str(data.get("website") or ""),
            address=str(data.get("address") or ""),
        )
        now = _utc_now()

        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT * FROM leads WHERE dedup_key = ?", (dedup_key,))
                existing = cur.fetchone()

                if existing:
                    merged = dict(existing)
                    updatable = [
                        "source",
                        "place_id",
                        "name",
                        "category",
                        "query",
                        "location_label",
                        "address",
                        "phone",
                        "email",
                        "website",
                        "socials",
                        "rating",
                        "reviews_count",
                        "latitude",
                        "longitude",
                        "site_title",
                        "site_summary",
                        "offerings",
                        "signals",
                        "site_crawled",
                        "ai_summary",
                        "ai_fit_score",
                        "ai_angle",
                        "email_subject",
                        "email_body",
                        "ai_provider",
                    ]
                    for field in updatable:
                        if field in data and data[field] not in (None, ""):
                            merged[field] = data[field]

                    if data.get("status"):
                        merged["status"] = data["status"]
                    elif merged.get("email_body"):
                        merged["status"] = "drafted"
                    elif merged.get("site_crawled"):
                        merged["status"] = "enriched"

                    merged["updated_at"] = now
                    cur.execute(
                        """
                        UPDATE leads SET
                            source=?, place_id=?, name=?, category=?, query=?, location_label=?,
                            address=?, phone=?, email=?, website=?, socials=?, rating=?,
                            reviews_count=?, latitude=?, longitude=?,
                            site_title=?, site_summary=?, offerings=?, signals=?, site_crawled=?,
                            ai_summary=?, ai_fit_score=?, ai_angle=?, email_subject=?, email_body=?,
                            ai_provider=?, status=?, updated_at=?
                        WHERE id=?
                        """,
                        (
                            merged["source"],
                            merged["place_id"],
                            merged["name"],
                            merged["category"],
                            merged["query"],
                            merged["location_label"],
                            merged["address"],
                            merged["phone"],
                            merged["email"],
                            merged["website"],
                            merged["socials"],
                            merged["rating"],
                            int(merged["reviews_count"] or 0),
                            float(merged["latitude"] or 0.0),
                            float(merged["longitude"] or 0.0),
                            merged["site_title"],
                            merged["site_summary"],
                            merged["offerings"],
                            merged["signals"],
                            int(merged["site_crawled"] or 0),
                            merged["ai_summary"],
                            int(merged["ai_fit_score"] or 0),
                            merged["ai_angle"],
                            merged["email_subject"],
                            merged["email_body"],
                            merged["ai_provider"],
                            merged["status"],
                            merged["updated_at"],
                            existing["id"],
                        ),
                    )
                    conn.commit()
                    cur.execute("SELECT * FROM leads WHERE id = ?", (existing["id"],))
                    return dict(cur.fetchone())

                status = data.get("status") or (
                    "drafted"
                    if data.get("email_body")
                    else ("enriched" if data.get("site_crawled") else "scouted")
                )
                cur.execute(
                    """
                    INSERT INTO leads (
                        dedup_key, source, place_id, name, category, query, location_label,
                        address, phone, email, website, socials, rating, reviews_count,
                        latitude, longitude, site_title, site_summary, offerings, signals,
                        site_crawled, ai_summary, ai_fit_score, ai_angle, email_subject,
                        email_body, ai_provider, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        dedup_key,
                        data.get("source", "places_api"),
                        data.get("place_id", ""),
                        name,
                        data.get("category", ""),
                        data.get("query", ""),
                        data.get("location_label", ""),
                        data.get("address", ""),
                        data.get("phone", ""),
                        data.get("email", ""),
                        data.get("website", ""),
                        data.get("socials", ""),
                        str(data.get("rating", "")),
                        int(data.get("reviews_count") or 0),
                        float(data.get("latitude") or 0.0),
                        float(data.get("longitude") or 0.0),
                        data.get("site_title", ""),
                        data.get("site_summary", ""),
                        data.get("offerings", ""),
                        data.get("signals", ""),
                        int(data.get("site_crawled") or 0),
                        data.get("ai_summary", ""),
                        int(data.get("ai_fit_score") or 0),
                        data.get("ai_angle", ""),
                        data.get("email_subject", ""),
                        data.get("email_body", ""),
                        data.get("ai_provider", ""),
                        status,
                        now,
                        now,
                    ),
                )
                conn.commit()
                cur.execute("SELECT * FROM leads WHERE id = ?", (cur.lastrowid,))
                return dict(cur.fetchone())
            finally:
                conn.close()

    def update_lead(self, lead_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
                row = cur.fetchone()
                if not row:
                    return None

                allowed = set(row.keys()) - {"id", "dedup_key", "created_at"}
                clean_updates = {k: v for k, v in updates.items() if k in allowed and v is not None}
                if not clean_updates:
                    return dict(row)

                clean_updates["updated_at"] = _utc_now()
                set_clause = ", ".join(f"{col} = ?" for col in clean_updates)
                values = list(clean_updates.values()) + [lead_id]
                cur.execute(f"UPDATE leads SET {set_clause} WHERE id = ?", values)
                conn.commit()
                cur.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
                return dict(cur.fetchone())
            finally:
                conn.close()

    def get_lead(self, lead_id: int) -> dict[str, Any] | None:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT * FROM leads WHERE id = ?", (lead_id,))
                row = cur.fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    def list_leads(
        self,
        status: str = "",
        search: str = "",
        has_email: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                query = "SELECT * FROM leads WHERE 1=1"
                params: list[Any] = []
                if status and status != "all":
                    query += " AND status = ?"
                    params.append(status)
                if has_email:
                    query += " AND email != ''"
                if search.strip():
                    q = f"%{search.strip()}%"
                    query += (
                        " AND (name LIKE ? OR email LIKE ? OR category LIKE ? "
                        "OR address LIKE ? OR offerings LIKE ? OR location_label LIKE ?)"
                    )
                    params.extend([q, q, q, q, q, q])
                query += " ORDER BY id DESC"
                cur = conn.cursor()
                cur.execute(query, params)
                return [dict(r) for r in cur.fetchall()]
            finally:
                conn.close()

    def delete_leads(self, lead_ids: list[int] | None = None) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                if lead_ids:
                    placeholders = ",".join("?" for _ in lead_ids)
                    cur.execute(f"DELETE FROM leads WHERE id IN ({placeholders})", lead_ids)
                else:
                    cur.execute("DELETE FROM leads")
                deleted = cur.rowcount
                conn.commit()
                return deleted
            finally:
                conn.close()

    def get_stats(self) -> dict[str, int]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT COUNT(*) FROM leads")
                total = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM leads WHERE email != ''")
                with_email = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM leads WHERE site_crawled = 1")
                enriched = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM leads WHERE email_body != ''")
                drafted = cur.fetchone()[0]
                return {
                    "total": total,
                    "with_email": with_email,
                    "enriched": enriched,
                    "drafted": drafted,
                }
            finally:
                conn.close()

    def get_offer_profile(self) -> OfferProfile:
        raw = self.get_preference("offer_profile")
        if raw:
            try:
                return OfferProfile.model_validate(raw)
            except Exception:
                pass
        return OfferProfile()

    def save_offer_profile(self, profile: OfferProfile) -> OfferProfile:
        self.set_preference("offer_profile", profile.model_dump())
        return profile

    def get_preference(self, key: str) -> Any:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT value_json FROM preferences WHERE key = ?", (key,))
                row = cur.fetchone()
                return json.loads(row["value_json"]) if row else None
            finally:
                conn.close()

    def set_preference(self, key: str, value: Any) -> Any:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO preferences (key, value_json) VALUES (?, ?)",
                    (key, json.dumps(value)),
                )
                conn.commit()
                return value
            finally:
                conn.close()

    def export_csv(self) -> str:
        leads = self.list_leads()
        buf = io.StringIO()
        fieldnames = [
            "name",
            "category",
            "location_label",
            "address",
            "phone",
            "email",
            "website",
            "socials",
            "rating",
            "reviews_count",
            "offerings",
            "signals",
            "ai_fit_score",
            "ai_summary",
            "ai_angle",
            "email_subject",
            "email_body",
            "source",
            "status",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(leads)
        return buf.getvalue()

    def export_json(self) -> str:
        return json.dumps(self.list_leads(), indent=2, ensure_ascii=False)
