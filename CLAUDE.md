# Driving Passion — Auto Import Calculator

**Klantstatus:** portfolio-project, live. Klant-intake in `client.md`; dit is tegelijk de git-repo van het product (zie README.md).

## Project Overview

Auto import calculator that determines whether importing a car from Germany to the Netherlands is profitable. Analyzes German listings (AutoScout24), calculates Dutch BPM tax, finds comparable Dutch listings, provides AI valuation, and calculates margin.

## Commands

### Backend (Modal)
```bash
cd modal-app && python3 -m modal deploy app.py   # Deploy backend
modal logs driving-passion                         # View production logs
```

### Frontend (Next.js)
```bash
cd web && npm install    # Install dependencies
cd web && npm run dev    # Local dev server (port 3000)
cd web && npm run build  # Production build
cd web && npm run lint   # Lint
```

### Secrets (one-time setup)
```bash
modal secret create apify-secret APIFY_TOKEN=<token>
modal secret create openrouter-secret OPENROUTER_API_KEY=<key>
```

Frontend auto-deploys via Vercel on push to main.

## Architecture

**Backend:** Python on Modal (modal.com) — 3 HTTP endpoints, 5 internal functions
**Frontend:** Next.js 14 + React 18 + TailwindCSS on Vercel — single-page app in `web/app/page.tsx`
**AI Valuation:** OpenRouter API with `anthropic/claude-sonnet-4` (configured in `constants.py`)

### Backend Modules (`modal-app/`)

| File | Purpose |
|------|---------|
| `app.py` | FastAPI endpoints (`/analyze`, `/health`, `/bpm`) + Modal function orchestration |
| `scrapers.py` | German listing extraction: direct HTTP + `__NEXT_DATA__` JSON parsing, Apify fallback |
| `dutch_market.py` | Parallel search on 5 Dutch platforms with deduplication and progressive matching |
| `bpm_calculator.py` | BPM tax calculation with keuzerecht (historical regime optimization) |
| `valuation.py` | AI valuation prompt construction and response parsing |
| `pricing_model.py` | Comparable scoring, depreciation rate, equipment adjustment |
| `constants.py` | All BPM tariffs, import costs, thresholds, Apify actors, AI model config |
| `utils.py` | Fuel type normalization, PHEV detection, weighted CO2 estimation |
| `user_agents.py` | Random user agent rotation for scraping |

### Data Flow
```
German URL → Scrape vehicle → Search 5 Dutch platforms (parallel)
                                       ↓
                              AI Valuation + BPM calculation
                                       ↓
                              Margin = Dutch value - (German price + BPM + import costs)
                                       ↓
                              GO (>€2500) / CONSIDER (>€1000) / NO-GO
```

### API Endpoints

- **POST /analyze** `{ "url": "https://autoscout24.de/..." }` — Full analysis pipeline (~45-60s)
- **GET /health** — Health check
- **POST /bpm** `{ "co2_gkm": 209, "fuel_type": "petrol", "first_registration_date": "2014-04-01" }` — BPM only

## Domain Knowledge

### BPM & Keuzerecht (critical business logic)

The BPM calculator implements **keuzerecht** (Article 110 VWEU): importers may choose any historical tax regime from the vehicle's first registration date to present. The calculator evaluates all 7 regimes (2020 H2 through 2026) and picks the lowest.

- **Formula:** `Rest BPM = (Gross BPM + Diesel surcharge) × (1 - depreciation%)`
- **Gross BPM:** CO2-bracket based, each regime has different brackets/rates
- **Diesel surcharge:** `(CO2 - 69) × rate` when CO2 > 70 g/km
- **Depreciation:** Forfaitaire tabel based on vehicle age in months
- **EV exemption:** Pre-2025 EVs get €0 BPM via keuzerecht
- **Pre-WLTP:** Cars before July 2020 show a warning (NEDC regime not implemented)
- **Verified regimes:** 2020 H2, 2024, 2025, 2026. Estimated: 2021, 2022, 2023
- **All tariffs:** `HISTORICAL_BPM_REGIMES` in `constants.py`

### PHEV Detection

PHEVs need special handling: their weighted CO2 (~40-60 g/km) is much lower than ICE-only CO2 (~180-250 g/km), causing massive BPM differences.

- `normalize_fuel_type()` checks hybrid BEFORE petrol/diesel (because "Elektro/Benzine" contains both)
- `is_phev_model_name()` detects PHEVs from model names (TFSI e, 330e, GTE, etc.)
- `estimate_phev_weighted_co2()` uses WLTP utility factor: `UF = 1 - e^(-0.0299 × range_km)`

### Scraping Strategy

**German listings (input):**
- **AutoScout24** (all domains: .de, .nl, .be, .com): Direct HTTP + `__NEXT_DATA__` JSON extraction. Apify actor `3x1t~autoscout24-scraper-ppr` as fallback on 403/429/parse errors.
- **Mobile.de**: Not working (Apify actor `3x1t~mobile-de-scraper` discontinued)
- Toggle: `USE_DIRECT_SCRAPING` in `constants.py`

**Dutch market (comparison) — 5 platforms searched in parallel:**
- AutoScout24 NL, AutoTrack.nl, Gaspedaal.nl (meta-aggregator), Occasions.nl — all via direct httpx
- Marktplaats.nl — via Apify actor `ivanvs~marktplaats-scraper`
- Results deduplicated by URL (Gaspedaal aggregates from other sites)
- Progressive search: starts ±1 year, expands to ±5 years until 5+ comparables found

## Troubleshooting

- **Scraping blocked (403/429):** Auto-fallback to Apify. If persistent: set `USE_DIRECT_SCRAPING = False` in constants.py
- **Parse errors:** Check Modal logs for "PARSE_ERROR" — AutoScout24 may have changed JSON structure
- **AI "model not found":** Check `DEFAULT_AI_MODEL` in constants.py (must be `anthropic/claude-sonnet-4`)
- **Missing Marktplaats results:** Actor must be added to Apify account: https://apify.com/ivanvs/marktplaats-scraper
- **Apify failures:** Check Modal secret `apify-secret` and Apify account credits
- **Logs:** `modal logs driving-passion`
