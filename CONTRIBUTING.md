# Contributing to PinPitch

Thank you for contributing to PinPitch! We aim to keep the codebase minimalist, fast, and easy to audit.

## Local Setup

```bash
python -m venv .venv
# Activate venv, then install with dev dependencies:
pip install -e ".[dev,browser]"
```

## Running Tests & Linting

Before opening a pull request, ensure all tests pass and code formatting is clean:

```bash
pytest -v
ruff check src tests
```

## Adding a Market Preset Pack

You can contribute a new industry or city preset pack by adding a JSON file in `presets/<your_preset>.json` following the structure in `presets/global_smb.json`:

- `id`: unique lowercase slug
- `name`: human-readable title
- `default_location`: `{ "label": "...", "lat": 0.0, "lng": 0.0, "radius_km": 10.0 }`
- `zones`: array of `{ "name": "...", "lat": 0.0, "lng": 0.0, "radius_km": 5.0 }`
- `keywords`: array of search query strings
- `domain_terms`: optional array of domain/product keywords to highlight when crawling websites
- `offer_template`: starter `OfferProfile` fields

## Security Guidelines

- Never commit `.env` files, API keys, or `.db` / `.csv` files containing personal data.
- Keep `is_safe_public_url` SSRF protections enabled on all external URL fetchers.
