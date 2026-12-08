# Driving Passion - Naslag

Hoort bij `CLAUDE.md` in deze map (de router die vanzelf laadt); verplaatst op 08-12-2026.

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

- **Formula:** `Rest BPM = (Gross BPM + Diesel surcharge) × (1 - depreciation%)`
- **Gross BPM:** CO2-bracket based, each regime has different brackets/rates
- **Diesel surcharge:** `(CO2 - 69) × rate` when CO2 > 70 g/km
- **Depreciation:** Forfaitaire tabel based on vehicle age in months
- **EV exemption:** Pre-2025 EVs get €0 BPM via keuzerecht
- **Pre-WLTP:** Cars before July 2020 show a warning (NEDC regime not implemented)

### PHEV Detection

PHEVs need special handling: their weighted CO2 (~40-60 g/km) is much lower than ICE-only CO2 (~180-250 g/km), causing massive BPM differences.

- `is_phev_model_name()` detects PHEVs from model names (TFSI e, 330e, GTE, etc.)
- `estimate_phev_weighted_co2()` uses WLTP utility factor: `UF = 1 - e^(-0.0299 × range_km)`

### Scraping Strategy

**German listings (input):**
- **AutoScout24** (all domains: .de, .nl, .be, .com): Direct HTTP + `__NEXT_DATA__` JSON extraction. Apify actor `3x1t~autoscout24-scraper-ppr` as fallback on 403/429/parse errors.
- **Mobile.de**: Not working (Apify actor `3x1t~mobile-de-scraper` discontinued)

**Dutch market (comparison) — 5 platforms searched in parallel:**
- AutoScout24 NL, AutoTrack.nl, Gaspedaal.nl (meta-aggregator), Occasions.nl — all via direct httpx
- Marktplaats.nl — via Apify actor `ivanvs~marktplaats-scraper`
- Results deduplicated by URL (Gaspedaal aggregates from other sites)
- Progressive search: starts ±1 year, expands to ±5 years until 5+ comparables found

## Troubleshooting

- **Scraping blocked (403/429):** Auto-fallback to Apify. If persistent: set `USE_DIRECT_SCRAPING = False` in constants.py
- **Parse errors:** Check Modal logs for "PARSE_ERROR" — AutoScout24 may have changed JSON structure
