# StocksIQ

A small FastAPI + vanilla-JS site over Screener.in for:

- **Vikrant's Fantastic Four** — four standing screens (MB Scan, Quality Scan, Punts, Deep Value) as live, refreshable result tables, each row deep-dived and tagged with a 🟢/🟡/🔴 **RAG status**.
- **Community Screens** — Screener.in's own pre-made screens, listed by name/link.
- **Stock Lookup** — enter any symbol, see its quick ratios and whether it currently passes each Fantastic Four screen's hard filters.

## RAG status (deep-dive)

Every row returned by a Fantastic Four screen is re-evaluated against that lens's hard
filters and auto-disqualifiers from Vikrant's Final Master Framework (`app/rag_engine.py`),
using the ratio columns Screener.in already returned for that query:

- 🟢 **Green** — clears every hard filter for that lens with current data
- 🟡 **Amber** — passes but borderline on a filter, a column is missing to verify one, or it
  trips a named risk flag (e.g. Stage 1B illiquidity, valuation stretch, "verify not a falling
  knife"). MB PUNT rows are always capped at Amber at best — they're inherently speculative.
- 🔴 **Red** — fails a hard filter or trips a named auto-disqualifier (pledging, P/E, market cap)

Hover a RAG cell to see the specific reasons behind its verdict. This re-verifies the
screen's own numbers per stock rather than only trusting query membership, but it is still a
**quantitative deep-dive only**. It does not attempt the qualitative Stage 4 checks (annual
report/MD&A, concall highlights, technical chart, shareholding trend) from the full IND SCAN
framework — those still need a manual or Claude-assisted deep-dive.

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
