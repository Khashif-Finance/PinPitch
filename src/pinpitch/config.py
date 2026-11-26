"""Environment-first configuration and secure local .env persistence.

Secrets (Google Maps API key, LLM API key) are loaded from environment variables
or a gitignored `.env` file and are never written to SQLite.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import dotenv_values, load_dotenv, set_key

LLM_PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "groq": {
        "label": "Groq Cloud",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "llama-3.3-70b-versatile",
        "requires_key": True,
        "models": [
            "llama-3.3-70b-versatile",
            "llama-3.1-8b-instant",
            "openai/gpt-oss-120b",
            "qwen/qwen3-32b",
        ],
    },
    "openai": {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "requires_key": True,
        "models": ["gpt-4o-mini", "gpt-4.1-mini", "gpt-4o"],
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "meta-llama/llama-3.3-70b-instruct",
        "requires_key": True,
        "models": [
            "meta-llama/llama-3.3-70b-instruct",
            "openai/gpt-4o-mini",
            "anthropic/claude-3.5-haiku",
        ],
    },
    "ollama": {
        "label": "Local Ollama",
        "base_url": "http://localhost:11434",
        "default_model": "llama3.2",
        "requires_key": False,
        "models": ["llama3.2", "qwen2.5", "mistral", "gemma2"],
    },
    "custom": {
        "label": "Custom OpenAI-Compatible (LM Studio / vLLM)",
        "base_url": "http://localhost:1234/v1",
        "default_model": "local-model",
        "requires_key": False,
        "models": [],
    },
}


def mask_secret(value: str) -> str:
    """Return a safe display hint without exposing the full secret."""
    clean = (value or "").strip()
    if not clean:
        return ""
    if len(clean) <= 6:
        return "••••••"
    return f"••••{clean[-4:]}"


@dataclass
class AppConfig:
    env_path: Path
    data_dir: Path
    presets_dir: Path
    host: str = "127.0.0.1"
    port: int = 8000

    @classmethod
    def load(cls, base_dir: Path | None = None) -> AppConfig:
        root = base_dir or Path.cwd()
        env_path = root / ".env"
        if env_path.exists():
            load_dotenv(env_path, override=False)

        data_dir = Path(os.environ.get("PINPITCH_DATA_DIR", str(root / "data")))
        presets_dir = Path(os.environ.get("PINPITCH_PRESETS_DIR", str(root / "presets")))
        host = os.environ.get("PINPITCH_HOST", "127.0.0.1")
        port = int(os.environ.get("PINPITCH_PORT", "8000"))
        return cls(
            env_path=env_path,
            data_dir=data_dir,
            presets_dir=presets_dir,
            host=host,
            port=port,
        )

    @property
    def db_path(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return self.data_dir / "pinpitch.db"

    @property
    def google_maps_api_key(self) -> str:
        return os.environ.get("GOOGLE_MAPS_API_KEY", "").strip()

    @property
    def llm_provider(self) -> str:
        prov = os.environ.get("LLM_PROVIDER", "groq").strip().lower()
        return prov if prov in LLM_PROVIDER_PRESETS else "groq"

    @property
    def llm_api_key(self) -> str:
        return (
            os.environ.get("LLM_API_KEY", "").strip()
            or os.environ.get("GROQ_API_KEY", "").strip()
            or os.environ.get("OPENAI_API_KEY", "").strip()
        )

    @property
    def llm_model(self) -> str:
        default_model = LLM_PROVIDER_PRESETS[self.llm_provider]["default_model"]
        return os.environ.get("LLM_MODEL", "").strip() or default_model

    @property
    def llm_base_url(self) -> str:
        custom = os.environ.get("LLM_BASE_URL", "").strip()
        if custom:
            return custom
        return LLM_PROVIDER_PRESETS[self.llm_provider]["base_url"]

    @property
    def default_map_source(self) -> str:
        """Default to Places API when a Google Maps API key is configured."""
        return "places_api" if self.google_maps_api_key else "playwright"

    def save_env_settings(self, updates: dict[str, str | None]) -> None:
        """Persist non-empty setting updates to os.environ and local gitignored .env."""
        allowed_keys = {
            "GOOGLE_MAPS_API_KEY",
            "LLM_PROVIDER",
            "LLM_API_KEY",
            "LLM_MODEL",
            "LLM_BASE_URL",
        }
        if not self.env_path.exists():
            self.env_path.write_text("# Local PinPitch secrets & configuration\n", encoding="utf-8")

        for key, value in updates.items():
            if key not in allowed_keys or value is None:
                continue
            val = value.strip()
            os.environ[key] = val
            set_key(str(self.env_path), key, val)

    def to_public_dict(self) -> dict[str, Any]:
        """Return non-sensitive config view safe to send to the web client."""
        return {
            "default_map_source": self.default_map_source,
            "has_google_maps_key": bool(self.google_maps_api_key),
            "google_maps_key_hint": mask_secret(self.google_maps_api_key),
            "llm_provider": self.llm_provider,
            "has_llm_key": bool(self.llm_api_key),
            "llm_key_hint": mask_secret(self.llm_api_key),
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "provider_presets": LLM_PROVIDER_PRESETS,
            "env_file_exists": self.env_path.exists(),
            "env_keys_present": list(dotenv_values(self.env_path).keys())
            if self.env_path.exists()
            else [],
        }
