# StocksIQ

A small FastAPI + vanilla-JS site over Screener.in for:

- **Vikrant's Super Heroes** — six standing screens (MB Scan, Quality Scan, Punts, Deep Value, Legacy Scan, Penny Scan) as live, refreshable result tables, each row deep-dived and tagged with a 🟢/🟡/🔴 **RAG dot**.
- **Strong Picks** — a seventh tab aggregating every stock that came out Green in one or more of the other six screens, tagged with which screen(s) it's coming from.
- **Community Screens** — Screener.in's own pre-made screens, listed by name/link.
- **Stock Lookup** — enter any symbol, see its quick ratios and whether it currently passes each Super Heroes screen's hard filters.
- **Verify** — every panel has a Verify button that saves its currently loaded data as a
  timestamped `.json` file to your local Downloads folder (no server round-trip - it's a
  client-side export of exactly what's on screen), for manual audit or record-keeping.

## Design

Maroon/gold-on-ivory palette inspired by Air India's 2023 brand refresh (deep maroon header,
warm gold accents, ivory/cream background in light mode). Based on the publicly documented
rebrand palette, not a pixel-for-pixel copy of airindia.com.

## RAG status (deep-dive)

Every row returned by a Super Heroes screen is deep-dived by `app/rag_engine.py`, which
implements the **IND SCAN 3-layer scoring spec** (July 2026) rather than one flat hard-AND
filter:

- **Layer 1 — hard filters.** Binary gate, per lens, thresholds from the Final Master
  Framework (MB Scan: ROCE, D/E, pledging, promoter holding + its change, 5yr sales/profit
  growth; similarly for Quality Scan and Deep Value). Any *known* filter failure, or a named
  auto-disqualifier (mcap, P/E, promoter holding < 35%), is immediate 🔴 **Red** — the specific
  filter is named in the hover tooltip. A filter the screen's columns don't cover is reported
  **Unknown**, not silently passed or failed.
- **Layer 2 — quality score (Q1–Q8).** A judgment score, not hard-AND. Cash conversion,
  receivable days, and capex load attempt a numeric read from scraped Screener columns; the
  rest (margin-trend quality, PAT-growth source, moat, notes-to-accounts, concentration) need
  an annual-report/MD&A/concall read. By default those are reported **Unknown and excluded
  from the score** — never defaulted to a fail. (Defaulting missing qualitative checks to zero
  is what makes every result cap out at Amber; this spec exists specifically to avoid that.)
  Optionally, set `ANTHROPIC_API_KEY` + `ENABLE_QUALITATIVE_REVIEW=true` to have those
  resolved for real via one Claude + web-search call per stock that already clears Layer 1
  (bounded cost, 7-day cache) — see `docs/RAG_SCORING_LOGIC.md` for details and cost notes.
- **Layer 3 — valuation.** Can only downgrade a clean pass to Amber ("good business, bad price
  right now" — e.g. PEG > 1), never upgrade a failing one.

🟢 **Green** requires a Layer 1 pass with *no unverifiable filters* and non-stretched valuation.
Layer 2 only pulls this **down** to Amber when it has *actual* data showing a mid/weak score —
having **no** Layer 2 data at all does not block Green (absence of data isn't evidence of a
problem; see `docs/RAG_SCORING_LOGIC.md` for why this matters). 🟡 **Amber** covers everything
short of a clean Green — unverifiable hard filters, a known mid/weak Layer 2 score, valuation
stretch, or MB Punt (inherently speculative, always capped at Amber at best). 🔴 **Red** is a
known Layer 1 failure or auto-disqualifier.

Hover a RAG dot to see the specific reasons. Whenever the qualitative Layer 2 checks weren't
actually resolved (i.e. the optional LLM review above is off), a "(review)" badge shows **inline next
to the dot** — not hover-only — so a Green never looks fully verified when it isn't. Values
prone to Screener.in data drift (P/B, ROCE, D/E, promoter %, pledging %, OPM, PEG) are also
sanity-bounds-checked; an implausible value shows a ⚠️ "verify on Screener.in directly" flag
instead of silently driving the result.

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
5. (Optional) To turn on the Layer 2B qualitative review — real Pass/Fail answers for moat,
   margin trend, etc, instead of always-Unknown — also set `ANTHROPIC_API_KEY` (your own key;
   this makes real, billed API calls) and `ENABLE_QUALITATIVE_REVIEW=true`. Leave both unset
   to keep the app exactly as before, at no extra cost.

## Notes

- Results are cached in-memory per screen for 1 hour (`?refresh=true` on the super-heroes/
  community-screens endpoints forces a re-fetch) to avoid hammering Screener.in on every tab click.
  Company-page enrichment (Debt/Equity, promoter %, growth) is cached per-symbol for 24 hours
  separately, so the same stock isn't re-scraped across lenses or repeat visits.
- This reuses the login/scraping approach from the [screener-mcp](https://github.com/vikrant-dureja/screener-mcp)
  project's `server.py`, adapted for a plain HTTP backend instead of MCP tool calls.
