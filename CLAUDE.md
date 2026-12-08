# Driving Passion — Auto Import Calculator

> **Onderhoud:** laadt vanzelf zodra een sessie iets in deze map opent; houd het onder 1.700 tokens (omvangtoets).
> Architectuur, API, BPM-uitleg, PHEV, scraping en troubleshooting staan in `naslag.md`.

**Klantstatus:** portfolio-project, live. Klant-intake in `client.md`; dit is tegelijk de git-repo van het product (zie README.md).

## Project Overview

Auto import calculator that determines whether importing a car from Germany to the Netherlands is profitable. Analyzes German listings (AutoScout24), calculates Dutch BPM tax, finds comparable Dutch listings, provides AI valuation, and calculates margin.

## Waar staat wat

| Onderdeel | Ga naar |
| --- | --- |
| Backend (Python op Modal, 3 HTTP endpoints) | `modal-app/`: `app.py` (FastAPI `/analyze`, `/health`, `/bpm`), `scrapers.py`, `dutch_market.py`, `bpm_calculator.py`, `valuation.py`, `pricing_model.py`, `utils.py` |
| Alle BPM-tarieven, importkosten, drempels, Apify-actors, AI-model | `constants.py` (`HISTORICAL_BPM_REGIMES`, `USE_DIRECT_SCRAPING`, `DEFAULT_AI_MODEL`) |
| Frontend (Next.js 14, Vercel) | `web/app/page.tsx` (single-page app) |
| Klant-intake, git-repo van het product | `client.md`, `README.md` |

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

## Harde regels

BPM en keuzerecht (kritische bedrijfslogica, details in `naslag.md` § BPM & Keuzerecht):

The BPM calculator implements **keuzerecht** (Article 110 VWEU): importers may choose any historical tax regime from the vehicle's first registration date to present. The calculator evaluates all 7 regimes (2020 H2 through 2026) and picks the lowest.

- **Verified regimes:** 2020 H2, 2024, 2025, 2026. Estimated: 2021, 2022, 2023
- **All tariffs:** `HISTORICAL_BPM_REGIMES` in `constants.py`

PHEV en scraping:

- `normalize_fuel_type()` checks hybrid BEFORE petrol/diesel (because "Elektro/Benzine" contains both)
- Toggle: `USE_DIRECT_SCRAPING` in `constants.py`

Als het stukgaat:

- **AI "model not found":** Check `DEFAULT_AI_MODEL` in constants.py (must be `anthropic/claude-sonnet-4`)
- **Missing Marktplaats results:** Actor must be added to Apify account: https://apify.com/ivanvs/marktplaats-scraper
- **Apify failures:** Check Modal secret `apify-secret` and Apify account credits
- **Logs:** `modal logs driving-passion`

## Naslag

Lees per sectie: `grep -n '^##' naslag.md`, dan `sed -n '<van>,<tot>p' naslag.md`.
