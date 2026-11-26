"""Universal AI website analyzer and cold email drafter.

Supports:
- Any OpenAI-compatible Chat Completions endpoint (Groq, OpenAI, OpenRouter, LM Studio, vLLM)
- Local Ollama (`/api/chat` + `/api/tags` model listing)
- Clean contextual fallback when no LLM is configured/reachable
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from pinpitch.config import LLM_PROVIDER_PRESETS, AppConfig
from pinpitch.models import OfferProfile

logger = logging.getLogger(__name__)


class AIEngine:
    def __init__(self, config: AppConfig, http_client: httpx.Client | None = None):
        self.config = config
        self._injected_client = http_client

    def list_ollama_models(self, base_url: str = "") -> list[str]:
        url = (base_url or self.config.llm_base_url or "http://localhost:11434").rstrip("/")
        url = url.removesuffix("/v1")
        try:
            client = self._injected_client or httpx.Client(timeout=3.0)
            should_close = self._injected_client is None
            try:
                resp = client.get(f"{url}/api/tags")
                if resp.status_code == 200:
                    models = resp.json().get("models") or []
                    return [m["name"] for m in models if isinstance(m, dict) and m.get("name")]
            finally:
                if should_close:
                    client.close()
        except Exception:
            pass
        return []

    def test_connection(
        self,
        provider: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        prov = (provider or self.config.llm_provider).lower()
        preset = LLM_PROVIDER_PRESETS.get(prov, LLM_PROVIDER_PRESETS["custom"])
        resolved_key = (api_key if api_key is not None else self.config.llm_api_key).strip()
        resolved_model = (model or self.config.llm_model or preset["default_model"]).strip()
        resolved_url = (base_url or self.config.llm_base_url or preset["base_url"]).rstrip("/")

        if preset["requires_key"] and not resolved_key:
            return {
                "ok": False,
                "message": f"{preset['label']} requires an API key. Add LLM_API_KEY in Settings or .env.",
            }

        client = self._injected_client or httpx.Client(timeout=httpx.Timeout(connect=3.0, read=15.0, write=5.0, pool=5.0))
        should_close = self._injected_client is None
        try:
            if prov == "ollama":
                models = self.list_ollama_models(resolved_url)
                ollama_root = resolved_url.removesuffix("/v1")
                resp = client.post(
                    f"{ollama_root}/api/chat",
                    json={
                        "model": resolved_model,
                        "messages": [{"role": "user", "content": "Reply with one word: OK"}],
                        "stream": False,
                    },
                )
                if resp.status_code == 200:
                    return {
                        "ok": True,
                        "message": f"Connected to Ollama ({resolved_model}).",
                        "models": models,
                    }
                return {
                    "ok": False,
                    "message": f"Ollama error ({resp.status_code}): {resp.text[:160]}",
                    "models": models,
                }

            headers = {"Content-Type": "application/json"}
            if resolved_key:
                headers["Authorization"] = f"Bearer {resolved_key}"

            endpoint = f"{resolved_url}/chat/completions"
            resp = client.post(
                endpoint,
                headers=headers,
                json={
                    "model": resolved_model,
                    "messages": [{"role": "user", "content": "Reply with one word: OK"}],
                    "max_tokens": 8,
                },
            )
            if resp.status_code == 200:
                return {"ok": True, "message": f"Connected to {preset['label']} ({resolved_model})."}
            return {"ok": False, "message": f"Provider error ({resp.status_code}): {resp.text[:180]}"}
        except Exception as exc:
            return {"ok": False, "message": f"Connection failed: {exc}"}
        finally:
            if should_close:
                client.close()

    def draft_email(self, lead: dict[str, Any], offer: OfferProfile) -> dict[str, Any]:
        """Analyze a lead's scraped website and draft a tailored B2B cold email."""
        system_prompt, user_prompt = self._build_prompts(lead, offer)
        prov = self.config.llm_provider
        preset = LLM_PROVIDER_PRESETS.get(prov, LLM_PROVIDER_PRESETS["custom"])
        api_key = self.config.llm_api_key
        model = self.config.llm_model
        base_url = self.config.llm_base_url.rstrip("/")

        parsed: dict[str, Any] | None = None
        provider_label = ""

        if prov == "ollama":
            parsed = self._call_ollama(base_url, model, system_prompt, user_prompt)
            provider_label = f"ollama/{model}"
        elif api_key or not preset["requires_key"]:
            parsed = self._call_openai_compat(base_url, api_key, model, system_prompt, user_prompt)
            provider_label = f"{prov}/{model}"

        if parsed:
            return {
                "ai_summary": str(parsed.get("company_summary") or "").strip(),
                "ai_fit_score": self._clamp_score(parsed.get("fit_score")),
                "ai_angle": str(parsed.get("buying_angle") or "").strip(),
                "email_subject": str(parsed.get("email_subject") or "").strip(),
                "email_body": str(parsed.get("email_body") or "").strip(),
                "ai_provider": provider_label,
            }

        return self._contextual_fallback(lead, offer)

    @staticmethod
    def _build_prompts(lead: dict[str, Any], offer: OfferProfile) -> tuple[str, str]:
        system_prompt = (
            "You are a sharp, concise B2B outbound strategist. Analyze the prospect's public Google Maps "
            "and website details, then write a genuinely personalized cold email pitching the sender's offer.\n"
            "Rules:\n"
            "- Reference concrete details from the prospect's website (offerings, focus, signals, or city).\n"
            "- Avoid generic filler ('I hope this email finds you well', 'I wanted to reach out').\n"
            "- Keep the email concise (100–160 words), scannable, and natural.\n"
            "- Return ONLY a valid JSON object matching this exact schema:\n"
            '{\n'
            '  "company_summary": "1-2 sentence summary of what the company does.",\n'
            '  "fit_score": 82,\n'
            '  "buying_angle": "1 sentence explaining why this specific company would care about the offer.",\n'
            '  "email_subject": "Short, specific, non-spammy subject line (4-9 words)",\n'
            '  "email_body": "Plaintext personalized email body with sender sign-off"\n'
            "}"
        )

        extra = f"\nExtra Instructions: {offer.extra_instructions}" if offer.extra_instructions else ""
        user_prompt = (
            f"=== PROSPECT ===\n"
            f"Company: {lead.get('name', '')}\n"
            f"Category: {lead.get('category') or lead.get('query') or 'Local Business'}\n"
            f"Location: {lead.get('address') or lead.get('location_label') or 'Unknown'}\n"
            f"Website: {lead.get('website') or 'None'}\n"
            f"Detected Offerings: {lead.get('offerings') or 'Not extracted'}\n"
            f"Credibility Signals: {lead.get('signals') or 'None detected'}\n"
            f"Website Digest:\n{lead.get('site_summary') or 'No website content available; tailor using name, category, and location.'}\n\n"
            f"=== SENDER OFFER ===\n"
            f"Sender Company: {offer.company_name}\n"
            f"Sender: {offer.sender_name} ({offer.sender_role})\n"
            f"Product/Service: {offer.product_name}\n"
            f"Value Proposition: {offer.value_proposition}\n"
            f"Call to Action: {offer.call_to_action}\n"
            f"Tone: {offer.tone}{extra}\n\n"
            "Return ONLY the JSON object."
        )
        return system_prompt, user_prompt

    def _call_openai_compat(
        self,
        base_url: str,
        api_key: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any] | None:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.6,
            "max_tokens": 750,
            "response_format": {"type": "json_object"},
        }

        client = self._injected_client or httpx.Client(timeout=httpx.Timeout(connect=3.0, read=35.0, write=5.0, pool=5.0))
        should_close = self._injected_client is None
        try:
            resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
            # Some local OpenAI-compatible servers reject response_format; retry once without it
            if resp.status_code == 400 and "response_format" in resp.text:
                payload.pop("response_format", None)
                resp = client.post(f"{base_url}/chat/completions", headers=headers, json=payload)

            if resp.status_code == 200:
                content = resp.json()["choices"][0]["message"]["content"]
                return self._parse_json(content)
            logger.warning("LLM request failed (%s): %s", resp.status_code, resp.text[:160])
        except Exception as exc:
            logger.warning("LLM request error: %s", exc)
        finally:
            if should_close:
                client.close()
        return None

    def _call_ollama(
        self,
        base_url: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
    ) -> dict[str, Any] | None:
        root = base_url.removesuffix("/v1")
        client = self._injected_client or httpx.Client(timeout=httpx.Timeout(connect=2.0, read=50.0, write=5.0, pool=5.0))
        should_close = self._injected_client is None
        try:
            resp = client.post(
                f"{root}/api/chat",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "format": "json",
                    "stream": False,
                    "options": {"temperature": 0.6},
                },
            )
            if resp.status_code == 200:
                content = (resp.json().get("message") or {}).get("content", "")
                return self._parse_json(content)
        except Exception as exc:
            logger.debug("Ollama call failed: %s", exc)
        finally:
            if should_close:
                client.close()
        return None

    @staticmethod
    def _parse_json(raw: str) -> dict[str, Any] | None:
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            match = re.search(r"\{[\s\S]*\}", raw)
            if match:
                try:
                    parsed = json.loads(match.group(0))
                    return parsed if isinstance(parsed, dict) else None
                except Exception:
                    return None
        return None

    @staticmethod
    def _clamp_score(val: Any) -> int:
        try:
            return max(1, min(100, int(val)))
        except Exception:
            return 72

    @staticmethod
    def _contextual_fallback(lead: dict[str, Any], offer: OfferProfile) -> dict[str, Any]:
        """Deterministic fallback draft when no LLM API key or local Ollama is configured."""
        name = lead.get("name") or "your team"
        cat = lead.get("category") or lead.get("query") or "business"
        loc = lead.get("location_label") or lead.get("address") or ""
        offerings = lead.get("offerings") or ""
        signals = lead.get("signals") or ""

        focus = offerings.split(",")[0].strip() if offerings else cat
        loc_clause = f" in {loc}" if loc else ""
        sig_clause = f" Noticed your focus on {signals} standards as well." if signals else ""

        summary = f"{name} is a {cat}{loc_clause}." + (
            f" Key offerings detected: {offerings}." if offerings else ""
        )
        angle = f"{offer.product_name} aligns directly with {name}'s {focus.lower()} operations."
        subject = f"Idea for {name} ({focus})"
        body = (
            f"Hi {name} team,\n\n"
            f"I was reviewing your {focus.lower()} work{loc_clause} and wanted to share a quick idea.{sig_clause}\n\n"
            f"At {offer.company_name}, we provide {offer.product_name}. {offer.value_proposition}\n\n"
            f"{offer.call_to_action}\n\n"
            f"Best,\n"
            f"{offer.sender_name}\n"
            f"{offer.sender_role}, {offer.company_name}"
        )

        score = 68 + (10 if offerings else 0) + (8 if lead.get("email") else 0) + (6 if signals else 0)
        return {
            "ai_summary": summary,
            "ai_fit_score": min(95, score),
            "ai_angle": angle,
            "email_subject": subject,
            "email_body": body,
            "ai_provider": "template-fallback",
        }
