"""Optional JSON Market Preset Pack loader.

PinPitch is global-first by default. Users can drop any JSON file into `presets/`
(such as `presets/global_smb.json`) to add regional zones, industry keywords,
domain terms, and starter offer templates without modifying code.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def load_presets(presets_dir: Path) -> list[dict[str, Any]]:
    """Load all valid JSON preset packs from presets_dir."""
    if not presets_dir.exists() or not presets_dir.is_dir():
        return []

    packs: list[dict[str, Any]] = []
    for path in sorted(presets_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("id") and data.get("name"):
                packs.append(data)
        except Exception as exc:
            logger.warning("Skipping invalid preset file %s: %s", path.name, exc)
    return packs


def get_preset_by_id(presets_dir: Path, preset_id: str) -> dict[str, Any] | None:
    if not preset_id:
        return None
    for pack in load_presets(presets_dir):
        if pack.get("id") == preset_id:
            return pack
    return None
