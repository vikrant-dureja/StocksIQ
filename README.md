# StocksIQ

A small FastAPI + vanilla-JS site over Screener.in for:

- **Vikrant's Fantastic Four** — four standing screens (MB Scan, Quality Scan, Punts, Deep Value) as live, refreshable result tables, each row deep-dived and tagged with a 🟢/🟡/🔴 **RAG dot**.
- **Strong Picks** — a fifth tab aggregating every stock that came out Green in one or more of the other four screens, tagged with which screen(s) it's coming from.
- **Community Screens** — Screener.in's own pre-made screens, listed by name/link.
- **Stock Lookup** — enter any symbol, see its quick ratios and whether it currently passes each Fantastic Four screen's hard filters.

## RAG status (deep-dive)

Every row returned by a Fantastic Four screen is deep-dived by `app/rag_engine.py`, which
implements the **IND SCAN 3-layer scoring spec** (July 2026) rather than one flat hard-AND
filter:

- **Layer 1 — hard filters.** Binary gate, per lens, thresholds from the Final Master
  Framework (MB Scan: ROCE, D/E, pledging, promoter holding + its change, 5yr sales/profit
  growth; similarly for Quality Scan and Deep Value). Any *known* filter failure, or a named
  auto-disqualifier (mcap, P/E, promoter holding < 35%), is immediate 🔴 **Red** — the specific
  filter is named in the hover tooltip. A filter the screen's columns don't cover is reported
  **Unknown**, not silently passed or failed.
- **Layer 2 — quality score (Q1–Q8).** A judgment score, not hard-AND. Only 4 of the 8 checks
  are derivable from scraped Screener columns (cash conversion, receivable days, capex load,
  concentration); the other 4 (margin-trend quality, PAT-growth source, moat, notes-to-accounts)
  need an annual-report/MD&A/concall read this app can't do. Those are reported **Unknown and
  excluded from the score** — never defaulted to a fail. (Defaulting missing qualitative checks
  to zero is what makes every result cap out at Amber; this spec exists specifically to avoid
  that.)
- **Layer 3 — valuation.** Can only downgrade a clean pass to Amber ("good business, bad price
  right now" — e.g. PEG > 1), never upgrade a failing one.

🟢 **Green** requires a Layer 1 pass with *no unverifiable filters* and non-stretched valuation.
Layer 2 only pulls this **down** to Amber when it has *actual* data showing a mid/weak score —
having **no** Layer 2 data at all does not block Green (absence of data isn't evidence of a
problem; see `docs/RAG_SCORING_LOGIC.md` for why this matters). 🟡 **Amber** covers everything
short of a clean Green — unverifiable hard filters, a known mid/weak Layer 2 score, valuation
stretch, or MB Punt (inherently speculative, always capped at Amber at best). 🔴 **Red** is a
known Layer 1 failure or auto-disqualifier.

Hover a RAG dot to see the specific reasons — including a standing "needs qualitative review"
note, since Layer 2's four qualitative checks are never fully automatable from Screener data
alone. This is a **quantitative deep-dive only**; it does not attempt Stage 4 (annual report,
concall, technical chart, shareholding trend) from the full IND SCAN framework.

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
