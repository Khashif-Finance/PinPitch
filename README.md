# PinPitch

**Drop a pin, craft a pitch.**

PinPitch is a minimalist, open-source Google Maps lead extractor and AI cold email drafter. It does two things and does them well:

1. **Scout & Enrich** — Extract business listings from any location worldwide using either the official **Google Maps Places API (New v1)** or keyless **Playwright** browser extraction, then crawl each business's public website to discover contact emails, social links, offerings, and credibility signals.
2. **Draft Personalized Outreach** — Analyze each prospect's website digest using **Groq**, **OpenAI**, **OpenRouter**, **Local Ollama**, or any OpenAI-compatible server to generate a concise company summary, fit score, buying angle, and tailored cold email ready to copy or open in your mail client.

---

## Highlights

- **Dual Map Providers**: Switch explicitly between **Google Places API (New v1)** (fast, reliable, ToS-compliant) and **Playwright** (keyless headless Chromium).
- **Minimalist Single-Screen Workspace**: Zero-tab split view with an inline command bar, collapsible interactive Leaflet map, live Server-Sent Events (SSE) progress streaming, and a slide-over inspector drawer.
- **Universal AI Support**: Works out of the box with Groq (`llama-3.3-70b-versatile`), OpenAI (`gpt-4o-mini`), OpenRouter, LM Studio, or 100% offline with Local Ollama (`llama3.2`, `qwen2.5`, `mistral`).
- **Global-First + Optional Market Preset Packs**: Search any city worldwide, or load a JSON preset pack from [`presets/`](presets/) (such as [`presets/global_smb.json`](presets/global_smb.json) or [`presets/industrial_b2b.json`](presets/industrial_b2b.json)) to pre-populate regional hubs, industry keywords, and offer templates.
- **Security & Privacy First**:
  - API keys live strictly in environment variables or your local gitignored `.env` file — never in SQLite.
  - Built-in SSRF guard blocks private, loopback, and cloud metadata IPs during website crawling.
  - All leads and drafts are stored locally in `data/pinpitch.db` with instant CSV and JSON export.
- **First-Class CLI**: Run headless extraction and drafting straight from your terminal (`pinpitch scout ...`).

---

## Architecture

```mermaid
flowchart LR
    UI["Minimalist Web UI / CLI"] --> Pipe["PinPitch Pipeline (SSE)"]
    Pipe --> P1["Google Places API (New v1)"]
    Pipe --> P2["Playwright Headless Browser"]
    P1 & P2 --> Enrich["SSRF-Safe Website Enricher"]
    Enrich --> AI["AI Drafter (Groq / OpenAI / Ollama)"]
    AI --> DB[("SQLite (data/pinpitch.db)")]
    DB --> Export["CSV / JSON / mailto:"]
```

---

## Quickstart

### 1. Install

```bash
git clone https://github.com/Khashif-Finance/PinPitch.git
cd PinPitch

python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

# Core install (Google Places API + Web UI + CLI):
pip install -e .

# Optional: include Playwright for keyless browser scraping & JS website fallback:
pip install -e ".[browser]"
playwright install chromium
```

### 2. Configure (`.env`)

Copy `.env.example` to `.env` (or configure keys directly inside the Web UI **Settings** modal):

```bash
cp .env.example .env
```

```ini
GOOGLE_MAPS_API_KEY=your_google_places_api_key
LLM_PROVIDER=groq
LLM_API_KEY=gsk_your_groq_key
LLM_MODEL=llama-3.3-70b-versatile
```

> **Note:** If you use **Local Ollama**, set `LLM_PROVIDER=ollama` and `LLM_MODEL=llama3.2` — no `LLM_API_KEY` is required.

### 3. Launch the Web Workspace

```bash
pinpitch
```

Opens `http://127.0.0.1:8000` in your browser.

---

## CLI Usage

```bash
# Start the local web UI on a custom port
pinpitch serve --port 8080

# Scout leads via Google Places API, crawl websites, draft emails, and export to CSV
pinpitch scout "Precision Machining & CNC" \
  --location "Chicago, IL" \
  --source places_api \
  --preset industrial_b2b \
  --limit 25 \
  --output leads.csv

# Scout leads via Playwright without AI drafting
pinpitch scout "Specialty Coffee Roaster" \
  --location "Austin, TX" \
  --source playwright \
  --limit 15 \
  --no-draft \
  --output austin_coffee.json

# Export all saved leads from local database
pinpitch export --format csv --output all_leads.csv
```

---

## Market Preset Packs (`presets/`)

PinPitch is global by default, but you can drop a JSON file into [`presets/`](presets/) to add one-click regional zones, industry keywords, domain terms, and a starter offer profile:

- [`presets/global_smb.json`](presets/global_smb.json) — General B2B agency & SaaS outreach preset.
- [`presets/industrial_b2b.json`](presets/industrial_b2b.json) — B2B manufacturing, industrial supply, and packaging outreach preset.

---

## Development & Testing

```bash
pip install -e ".[dev]"
pytest -v
ruff check src tests
```

---

## Responsible Use & Disclaimer

- **Google Maps Terms of Service**: For production or commercial workflows, we strongly recommend using the official **Google Maps Places API (New v1)** provider (`--source places_api`). The optional Playwright module is provided for educational, testing, and research purposes; users are responsible for complying with applicable Terms of Service and local regulations.
- **Outbound Ethics**: PinPitch intentionally does **not** include an automated bulk SMTP spam blaster. Every AI-drafted email is meant to be reviewed by a human and sent thoughtfully.

---

## License

Released under the [MIT License](LICENSE).
