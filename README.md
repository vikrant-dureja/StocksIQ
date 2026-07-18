# StocksIQ

A small FastAPI + vanilla-JS site over Screener.in for:

- **Vikrant's Fantastic Four** — four standing screens (MB Scan, Quality Scan, Punts, Deep Value) as live, refreshable result tables.
- **Community Screens** — Screener.in's own pre-made screens, listed by name/link.
- **Stock Lookup** — enter any symbol, see its quick ratios and whether it currently passes each Fantastic Four screen's hard filters.

## Scope note

The stock-lookup verdict is a **quantitative pre-screen only**. It checks whether a symbol
appears in each screen's live Screener.in result set — i.e. whether it passes that screen's
numeric hard filters right now. It does **not** attempt the qualitative Stage 2-4 checks
(moat, annual report read, concall highlights) from the full IND SCAN framework — those
still need a manual or Claude-assisted deep-dive.

## Local development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in your Screener.in login
uvicorn app.main:app --reload
```

Open http://localhost:8000

## Deploying to Render

1. Push this repo to GitHub.
2. In Render, "New +" → "Blueprint" → point at this repo (`render.yaml` is already configured).
3. After the service is created, go to its **Environment** tab and set `SCREENER_USERNAME` /
   `SCREENER_PASSWORD` — these are marked `sync: false` in `render.yaml` so they're never
   stored in the repo or in git history.
4. Deploy. The app logs into Screener.in on startup; check `/api/health` to confirm
   `logged_in: true`.

## Notes

- Results are cached in-memory per screen for 1 hour (`?refresh=true` on the fantastic-four/
  community-screens endpoints forces a re-fetch) to avoid hammering Screener.in on every tab click.
- This reuses the login/scraping approach from the [screener-mcp](https://github.com/vikrant-dureja/screener-mcp)
  project's `server.py`, adapted for a plain HTTP backend instead of MCP tool calls.
