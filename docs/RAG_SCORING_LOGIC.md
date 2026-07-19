# RAG Scoring Logic — exact reference (v2, gap-fix pass)

This documents **exactly** what `app/rag_engine.py` does, field by field, so you can trace
any live result back to a specific line of logic. v2 incorporates the 5 gap fixes from the
"RAG_SCORING_LOGIC — GAP FIXES (v2)" review. v2.1 and v2.2 fix the actual root causes of the
persistent "everything is Amber" symptom (missing screen columns, then Debt/Equity); v2.3
fixes its final cause, Pledging %. If a result still looks wrong after reading this, the fix
is almost always one of:

1. A column-header keyword match in `_find()` doesn't match what Screener.in actually
   named that column (see "How to verify against a real result" at the bottom).
2. A query in `app/super_heroes.py` doesn't include a field this doc says is needed.
3. A field genuinely isn't available anywhere yet (see "Known, deliberate limitations").

## v2.1 — the real root cause of "always Amber" (fixed)

A live sample confirmed Screener.in's `screen/raw/` endpoint returns a **fixed default
column set** — S.No, Name, CMP, P/E, Mar Cap, Div Yld, NP Qtr, Qtr Profit Var, Sales Qtr, Qtr
Sales Var, ROCE, ROE 3Yr, 1Yr return, Down, 3Yrs return, Sales Var 3Yrs, Profit Var 3Yrs, 200
DMA, Free Cash Flow, FCF Prev Ann — **regardless of what's in the query**. It does NOT add a
column per filtered metric, which was the original (wrong) assumption this whole engine was
built on. So Debt/Equity, Promoter holding %, Pledging %, Change in promoter holding, and 5yr
sales/profit growth were never in the data at all, for any lens, ever — not a keyword-match
bug, a data-availability one.

**Fix:** `screener_client.get_full_ratios(symbol)` fetches each result row's company page
directly and scrapes the fields the preview table omits — the "Compounded Sales/Profit
Growth" boxes (5yr row), the shareholding-pattern table's latest-quarter Promoter
holding/pledge/change, and (v2.2) Debt/Equity itself, computed from the Balance Sheet
section as Borrowings ÷ (Equity Capital + Reserves) using the latest annual column — the
standard definition, and the same source Screener's own site uses. `main.py._attach_rag`
calls this (capped at 3 concurrent requests, on top of the global request throttle in
`screener_client._get()`) and merges it into the row before scoring.

Debt/Equity is skipped (left Unknown, never forced) for balance sheets that don't have a
plain "Borrowings" row — banks/NBFCs report structurally differently (deposits, not
borrowings) and applying this formula to them would be actively wrong, not just imprecise.

## v2.3 — Pledging %'s final blocker: absence isn't always Unknown

Even with v2.1/v2.2, every single result still capped at Amber for one reason: Pledging %
was never resolving. Root cause (confirmed, not guessed this time): Screener.in's
shareholding-pattern page only renders an explicit "Pledged" line when pledging is
genuinely non-zero — for a clean stock there's nothing on the page to scrape at all, which
is indistinguishable from a scrape failure by looking at markup alone.

Two-part fix:
- **Trust the query filter first — generalized to every Layer 1 field, not just pledging.**
  Every hard-filter field in every lens is, by construction, already guaranteed by that
  lens's own screener query (the queries were built FROM these exact thresholds - see
  `super_heroes.py`). `_query_confirms(lens_key, field_keyword, op, threshold)` parses the
  lens's query string into `(field, operator, value)` clauses and checks whether one already
  guarantees at least as strict a bound as ours. Every `_hard_gt`/`_hard_lt` call across
  `mb_scan`/`quality_scan`/`deep_value` now passes `query_confirmed=` this check. This
  matters well beyond pledging: `quality_scan`'s OPM and Interest Coverage Ratio, and
  `deep_value`'s Price/Book, are never exposed as scrapeable fields *anywhere* on
  Screener.in - without query-trust those two lenses could never reach Green at all, no
  matter how clean the business. A real scraped value, when one *is* available, always
  takes priority - query-trust only fills in when the company-page scrape has nothing.
- **Fallback for pledging specifically** (the field most likely to have no scrapeable value
  even to trust, since a lens without a pledge filter would have nothing to fall back on):
  `get_full_ratios()` distinguishes "the whole shareholding section is missing" (a real
  scrape failure, stays Unknown) from "the Promoter row rendered fine but no 'Pledg' text
  appears anywhere in that section" (Screener's
  convention for 0%, resolved as `"0.00"`).

Also fixed in this pass: `deep_value`'s "Down from 52w high" check looked for a header
containing both "down" and "52" - but the real column is literally `"Down %"`, no "52" in
it. Broadened the keyword match. And a request-storm bug where the company-page enrichment,
combined with loading all screens plus Strong Picks, fired dozens of concurrent
requests at Screener.in in a few seconds - throttled globally with a minimum interval and
automatic 429 backoff-retry (see `screener_client._get()`).

## v2.4 — renamed to Vikrant's Super Heroes, added Legacy Scan, performance pass

- Renamed throughout: `app/fantastic_four.py` → `app/super_heroes.py`, `FANTASTIC_FOUR` →
  `SUPER_HEROES`, `/api/fantastic-four` → `/api/super-heroes`. Pure rename, no scoring change.
- Added a 5th lens, **`legacy_scan`** ("Legacy Scan") - verifies already-proven 10-25yr
  compounders that are still safe to hold long-term, as opposed to `mb_scan`'s forward
  speculation on small, undiscovered names. Implements only the framework's Layer-1-equivalent
  numeric hard gate (ROCE>15, ROE>15, D/E<0.5, Promoter>30, Pledge<5, 10yr sales/profit
  growth>12, Dividend payout>15, Mcap>10,000 Cr); the framework's qualitative Parts 2-3
  (CAGR-consistency across multi-year windows, capital-allocation/split-bonus history, crisis
  survival, succession, moat trajectory) route through the same Layer 2/2B machinery as every
  other lens's non-numeric checks - no bespoke code. `legacy_scan` is automatically included in
  Strong Picks (`_strong_picks_results` iterates the lens dict generically).
- Note: 10yr sales/profit growth and Dividend Payout Ratio aren't scraped by
  `get_full_ratios()` (which only pulls the 5yr growth row) - these three checks resolve via
  the query-trust fallback (`query_confirmed`) rather than a real per-stock value, same as
  `quality_scan`'s OPM/Interest Coverage do today.
- Performance: `get_full_ratios()` now caches per-symbol for 24h (`screener_client.py`) - the
  same stock's company page was being re-scraped from scratch every time it appeared in *any*
  lens's results, including duplicate fetches across lenses within one Strong Picks pull.
  Startup login is now fire-and-forget rather than blocking FastAPI from serving traffic. The
  frontend prefetches the remaining lenses one at a time (staggered, not concurrent) after the
  first tab loads, so switching tabs usually hits an already-warm cache. The global request
  throttle was loosened (`Semaphore(2)`→`(5)`, 0.6s→0.15s minimum interval) per explicit user
  request, accepting the re-block risk in exchange for speed - the 429 backoff-retry safety net
  is unchanged.

## Decision tree (current code, top to bottom)

```
1. Any Layer 1 hard filter KNOWN to fail?           -> RED (filter named)
2. Any named auto-disqualifier triggered?           -> RED (disqualifier named)
3. Any Layer 1 hard filter UNKNOWN (no column, or
   an implausible value caught by the sanity check)? -> AMBER ("hard filter unverifiable")
4. [If Layer 2B qualitative review is enabled and
   resolved] any governance red flag reported?        -> RED (flag named)
5. Layer 3: PEG > 1 (valuation stretched)?            -> AMBER
6. Layer 2 has real data AND scores weak/mixed?       -> AMBER
7. Otherwise (Layer 1 clean pass, not expensive,
   and Layer 2 either confirms quality OR has
   no data to say otherwise)                          -> GREEN
```

Step 7 is the important one: **having zero Layer 2 data does not block Green.** Only an
*actual* known weak signal (a real Layer 1 fail, a real expensive PEG, a real weak Layer 2
score, or a governance red flag) pulls a result down. Absence of data is never treated as a
negative signal — that was the exact bug that made everything cap at Amber previously.

Every result also carries a `needs_review` flag: **True** whenever Q1/Q2/Q3/Q6/Q8 weren't
actually resolved (i.e. the Layer 2B qualitative engine is off, or wasn't reached). The UI
shows this as a visible inline "(review)" badge next to the RAG dot — not hover-only — so a Green
can never be mistaken for a fully-verified one at a glance.

---

## Gap 1 — sanity bounds (data-conflict detection)

Screener.in's own data can disagree with itself — confirmed real case: Bondada Engineering
showed P/B of 5.31 on one page and 54.51 on another, a 10x spread. `_bounded()` rejects a
value outside a sane range for these fields, demoting it to Unknown (never used as-is) plus
a standing `⚠️ ... looks implausible ... verify on Screener.in directly` flag in the hover
tooltip:

| Field | Bounds |
|---|---|
| ROCE | -100 to 200 |
| Debt/Equity | 0 to 20 |
| Price/Book | 0 to 30 |
| Pledging % | 0 to 100 |
| Promoter holding % | 0 to 100 |
| OPM | -200 to 100 |
| PEG | -50 to 50 |

Applied everywhere these fields are read across Layer 1 and Layer 3 (`mb_scan`,
`quality_scan`, `deep_value`, and the PEG check in `_layer3_expensive`).

---

## Layer 1 — hard filters (binary gate, per lens)

Every check below calls `_find(row, keyword_groups)` (or `_bounded()` for the fields in the
Gap 1 table above), which scans the **actual column headers** Screener.in returned for that
query (lowercased) and looks for a header containing every keyword in a group. If no header
matches, or the value fails its sanity bounds, the check is `unknown` — not a silent pass or
fail.

### `mb_scan` (MB Scan / Multibagger)

| # | Field | Keywords matched | Threshold |
|---|---|---|---|
| 1 | ROCE (bounded) | `roce` | > 20 |
| 2 | Debt/Equity (bounded) | `debt` + `equity` | < 0.5 |
| 3 | Pledging % (bounded) | `pledg` | < 5 |
| 4 | Promoter holding % (bounded) | `promoter` + `hold` | > 40 |
| 5 | Change in promoter holding | `change` + `promoter` | > -2 |
| 6 | 5yr sales growth | `sales` + `growth` + `5` | > 10 |
| 7 | 5yr profit growth | `profit` + `growth` + `5` | > 10 |

FCF-positive-2-years is **not** independently re-checked (no FCF column in the summary
table) — it relies on the underlying screener query already having filtered on it.

**Auto-disqualifiers** (instant Red, independent of the table above):
- Market cap (`market`+`cap`) > ₹50,000 Cr
- P/E (`price`+`earning`, or `p/e`) > 100
- Promoter holding < 35%

**Flag** (downgrades a clean pass to Amber, does not fail it):
- Stage 1B illiquidity: P/E < 1 **and** promoter holding > 60%
- Any Gap 1 sanity-bound trip on ROCE/D-E/Pledging/Promoter holding

### `quality_scan` (Quality Scan)

| Field | Keywords | Threshold |
|---|---|---|
| ROCE (bounded) | `roce` | > 18 |
| ROE | `roe`, or `return`+`equity` | > 15 |
| Debt/Equity (bounded) | `debt`+`equity` | < 0.75 |
| Pledging % (bounded) | `pledg` | < 10 |
| 5yr sales growth | `sales`+`growth`+`5` | > 8 |
| 5yr profit growth | `profit`+`growth`+`5` | > 8 |
| OPM (bounded) | `opm` | > 12 |
| Interest coverage | `interest`+`coverage` | > 4 |
| Promoter holding % (bounded) | `promoter`+`hold` | > 25 |

**Auto-disqualifier (Gap 3 fix):** P/E > 45 — aligned to the Final Master Framework's Q SCAN
ceiling, no longer the loosened 60. **Flag:** P/E between 35 and 45 ("check vs own 5yr
median before treating as Fair"). The query itself also filters `Price to Earning < 45` at
the source, so this code check mainly guards against stale cache / future query drift.

### `deep_value` (Deep Value)

| Field | Keywords | Threshold |
|---|---|---|
| ROCE (bounded) | `roce` | > 16 |
| Debt/Equity (bounded) | `debt`+`equity` | < 0.6 |
| Promoter holding % (bounded) | `promoter`+`hold` | > 45 |
| Pledging % (bounded) | `pledg` | < 5 |
| 5yr sales growth | `sales`+`growth`+`5` | > 10 |
| P/E | `price`+`earning`, or `p/e` | < 18 |
| Price/Book (bounded) | `price`+`book` | < 3 |
| 5yr profit growth | `profit`+`growth`+`5` | > 10 |
| Down from 52w high | `down`+`52` | > 25 |

**Flag** (not a fail): down-from-high > 50% — "verify this is contrarian value, not a
falling knife."

### `legacy_scan` (Legacy Scan)

| Field | Keywords | Threshold |
|---|---|---|
| ROCE (bounded) | `roce` | > 15 |
| ROE | `roe`, or `return`+`equity` | > 15 |
| Debt/Equity (bounded) | `debt`+`equity` | < 0.5 |
| Promoter holding % (bounded) | `promoter`+`hold` | > 30 |
| Pledging % (bounded) | `pledg` | < 5 |
| 10yr sales growth | `sales`+`growth`+`10` | > 12 |
| 10yr profit growth | `profit`+`growth`+`10` | > 12 |
| Dividend payout ratio | `dividend`+`payout` | > 15 |
| Market cap | `market`+`cap` | > 10,000 |

No lens-specific auto-disqualifiers or flags beyond the standard Gap 1 sanity-bound flags.
10yr sales/profit growth and dividend payout aren't scraped by `get_full_ratios()` (only the
5yr growth row is pulled) - these three resolve via query-trust (`_query_confirms`) rather
than a real per-stock value, same as `quality_scan`'s OPM/Interest Coverage. The framework's
qualitative Parts 2-3 (CAGR-consistency windows, capital-allocation/split-bonus history,
crisis survival, succession, moat trajectory) are not implemented as bespoke checks - they
route through the standard Layer 2/2B "needs qualitative review" machinery like every other
lens's Q1/Q2/Q3/Q6/Q8.

### `penny_scan` (Penny Scan) — deliberately stricter than every other lens, tiered A+/A/B+

**Sourcing query is the "B+" (loosest) query, not the strict thresholds below.** The original
exact `Pledged percentage = 0` + hard `Current price < 100` query returned zero results, for two
confirmed reasons: (1) Screener.in leaves the pledging field blank/null for genuinely zero-pledge
companies rather than storing a literal `0`, so an exact-match query silently excludes every truly
clean company; (2) bare `Free cash flow > 0` is not a recognized Screener.in field name and
silently returns zero results with no error - live isolation testing found this was the dominant
cause (a 230-candidate intermediate query collapsed to 0 the instant this clause was added). The
correct field is `Free cash flow last year > 0`, the same one every other lens already uses. A
hard CMP ceiling combined with a market-cap floor also over-constrains the pool independently
(mcap ÷ price = share count, forcing an implausible share count for genuine Indian micro-caps).
The query now sources at `ROCE>17, D/E<0.4, Pledged<1, Promoter>40, Sales/Profit growth 5yr>12,
FCF last year>0, 100<Mcap<1000`, and `_penny_scan` classifies each candidate against the *strict*
framework:

| Field | Keywords | Strict (Tier A+/A) | Soft floor (Tier B+, query's own bound) |
|---|---|---|---|
| ROCE (bounded) | `roce` | > 20 | > 17 |
| Debt/Equity (bounded) | `debt`+`equity` | < 0.3 | < 0.4 |
| Promoter holding % (bounded) | `promoter`+`hold` | > 50 | > 40 |
| 5yr sales growth | `sales`+`growth`+`5` | > 15 | > 12 |
| 5yr profit growth | `profit`+`growth`+`5` | > 15 | > 12 |

A value the company-page scrape can't resolve is trusted as clearing the soft floor (the sourcing
query already guarantees it), never the strict bar. **Tier logic** (only applies if zero
auto-disqualifiers and zero outright fails, i.e. no dimension misses even the soft floor):
- 0 soft misses + CMP < ₹50 → **Tier A+**
- 0 soft misses + CMP ₹50–250 → **Tier A**
- exactly 1 soft miss (named in the reasons) + CMP < ₹250 → **Tier B+**
- more than 1 soft miss → Red (fails PENNY SCAN's "at most one soft miss" rule)
- CMP outside ₹0–250 with 0 soft misses → Unclassified, flagged for manual review

Auto-disqualifiers (instant Red, independent of tier):
- Any pledging at all (> 0%, not the usual < 5%) — zero tolerance for this price band.
- P/E < 2 with promoter holding > 60% — the Taparia/Jindal Poly illiquidity signature.
- Market cap < ₹100 Cr — below the framework's own verifiability floor.

FCF positive isn't independently re-derivable from scraped columns — trusted via the sourcing
query, same logic as MB Scan's FCF note. Two flags are *always* appended regardless of tier: a
reminder that auditor opinion, name/business-change history and BSE/NSE penalty history can't be
checked from scraped data, and a mandatory Stage 2 liquidity note (avg daily ₹ value traded isn't
scraped either). Since any non-empty flag list caps a result at Amber (never silent Green), this
means **Penny Scan can never auto-confirm Green at any tier** — even a clean Tier A+ call always
needs a human to close the liquidity/governance loop first, matching the framework's "assume
guilty until proven clean" base rate for this price band.

### `punts` (MB Punt) — separate, simpler framework, no Layer 2/3

Kill-switches only, outside the Layer 1-3 architecture:
- Pledging (`pledg`) > 25 -> Red
- P/E (`price`+`earning`, or `p/e`) > 100 -> Red
- **(Gap 5 fix)** Both quarterly sales growth AND quarterly profit growth columns missing
  entirely -> Red ("no sales/profit data available at all... high risk of a
  pure-narrative/no-revenue stock")
- Otherwise checks quarterly sales growth (`sales`+`growth`) > 40 and profit growth
  (`profit`+`growth`) > 50 (unknown -> Amber, never Red)
- **Always capped at Amber even on a clean pass** — MB Punt is inherently speculative by
  the framework's own definition, this is deliberate, not a bug.

---

## Layer 2 — quality score (Q1-Q8)

Only fires if Layer 1 is a fully-verified pass (no unknowns) with no disqualifiers/fails.

| # | Check | Keywords | Derivable today? |
|---|---|---|---|
| Q1 | Margin trend (structural vs cyclical) | — | Only via Layer 2B (LLM), else always Unknown |
| Q2 | PAT-growth source (revenue/margin vs one-off) | — | Only via Layer 2B (LLM), else always Unknown |
| Q3 | Moat (nameable competitive advantage) | — | Only via Layer 2B (LLM), else always Unknown |
| Q4 | Cash conversion, (OCF or FCF) ÷ PAT | `operating`+`cash` / `free`+`cash`+`flow`, PAT via `net`+`profit` | Yes, if a Free Cash Flow or OCF column exists — **now true for all four lenses** since Gap 2 added `Free cash flow last year > 0` to `quality_scan` and `deep_value`'s queries (already present in `mb_scan`'s) |
| Q5 | Receivable days | `debtor`+`days` | Yes, all four lenses now include `Debtor days` (mb_scan < 60, quality_scan/deep_value < 90 per Gap 2) |
| Q6 | Notes-to-accounts (contingent liabilities etc) | — | Only via Layer 2B (LLM), else always Unknown |
| Q7 | Capex vs market cap | `capital`+`expenditure`/`capex`, `market`+`cap` | **No current query includes a capex field** — always Unknown |
| Q8 | Customer/segment concentration | — | Only via Layer 2B (LLM), else always Unknown (Screener has no numeric field for this at all) |

Scoring for whichever checks resolve: Pass = 1pt, Partial = 0.5pt, Fail = 0pt. Ratio =
score ÷ (number of checks that resolved, i.e. excluding Unknowns).

- ratio ≥ 0.625 -> tier `green`
- ratio ≥ 0.375 -> tier `amber`
- ratio < 0.375 -> tier `red_lean` (still shows as Amber in the final label, flagged
  "weak despite hard filters passing")
- **zero checks resolved at all** -> tier `unscored` — does **not** downgrade Green

### Gap 4 — Layer 2B qualitative resolution (optional, opt-in)

By default Q1/Q2/Q3/Q6/Q8 are always Unknown — no numeric Screener.in field can answer them.
`app/qualitative_engine.py` can resolve them for real: for any stock that already cleared
Layer 1 cleanly, it makes **one Claude API call with the web-search tool** to research the
company and answer all five as Pass/Partial/Fail/Unknown with a reason, plus flag any
governance red flag (promoter pledging changes, SEBI actions, auditor qualifications,
NCLT/merger history that artificially inflates numbers — e.g. exactly the One Global
Services merger-artifact-ROCE case).

**This is opt-in and fully inert until you set both:**
- `ANTHROPIC_API_KEY` — your own key; this makes real, billed API calls
- `ENABLE_QUALITATIVE_REVIEW=true`

Without both, behavior is identical to before this feature existed (Q1/Q2/Q3/Q6/Q8 stay
Unknown, standing note shown). With both set:
- Only fires for stocks that already pass Layer 1 cleanly (bounded cost — not run on the
  whole result set)
- Capped at 3 concurrent calls per screen refresh
- Cached per symbol for 7 days (qualitative facts don't change daily)
- A `governance_flag` in the response forces the result to Red immediately, regardless of
  Layer 1/2/3

This is the highest-value gap: without it, **a stock like One Global Services (or Goldiam
International, Radhika Jeweltech per the calibration set) can still show Green** on Layer 1 +
Layer 3 alone — those specifically require Q1/Q3/Q6 to catch, and until Layer 2B is enabled
and actually resolves them, this is expected, not a new bug.

---

## Layer 3 — valuation

PEG (bounded, `peg`) > 1 -> stretched, caps a clean pass at Amber. (P/E vs the stock's own
3-year median from the framework isn't implemented — that needs historical P/E data this
app doesn't scrape.)

---

## Known, deliberate limitations (not bugs)

- **Debt/Equity is Unknown for banks/NBFCs and any company whose Balance Sheet section
  doesn't have a plain "Borrowings" row** (v2.2) — their financial statements are
  structured differently (deposits, not borrowings) and applying the standard formula to
  them would be wrong. For everything else it's computed from the Balance Sheet.
- Q7 (capex vs market cap) has no query field or company-page scrape anywhere yet — always
  Unknown regardless of Layer 2B.
- Without Layer 2B enabled, Q1/Q2/Q3/Q6/Q8 are always Unknown — the `needs_review` badge is
  therefore always shown unless you opt into the LLM resolver.
- MB Punt is always capped at Amber at best, by design.
- Any single stock can only reach Green through Layer 1 + (optionally) Layer 2/3 — it can
  never be upgraded past what Layer 1 allows.
- `get_full_ratios()`'s company-page scrape (Compounded Growth boxes, shareholding pattern)
  is best-effort and not verified against a live page from this environment (screener.in is
  blocked here) — if a result's Sales/Profit growth or Promoter holding still shows
  "unverifiable" after v2.1, that scrape is the next thing to check (see below).

## How to verify against a real result

1. Hit `/api/super-heroes/mb_scan?refresh=true` (or any lens) on the running app.
2. Pick one stock row and list its actual column keys (everything not starting with `_`).
   Debt/Equity aside, most fields should now resolve via `get_full_ratios()`'s company-page
   scrape (Promoter holding, Pledged percentage, Change in promoter holding, Sales/Profit
   growth 5Years) rather than being in the screen's own preview columns at all.
3. For each Layer 1 field in the tables above, check the exact header text and confirm it
   contains the keyword group listed. If a real header doesn't contain the expected
   keywords, that's a live bug to report.
4. Cross-check the row's `_rag_reasons` field (the hover tooltip text) against the
   thresholds above — every fail/disqualifier/flag should trace to a specific line in this
   doc. `_needs_qual_review` (true/false) explains the inline "(review)" badge.
5. If a value looks suspiciously large/negative/off, check whether it tripped a Gap 1
   sanity bound (message starts with `⚠️`) — that's working as intended, not a bug; the
   real fix there is to verify the number directly on Screener.in.
6. If Sales growth/Profit growth/Promoter holding still show "not in this screen's columns"
   after v2.1, the company-page scrape in `get_full_ratios()` likely doesn't match that
   company's actual page structure (e.g. a different heading wording, or a shareholding
   table with a different id) — paste the company page's relevant HTML section so the
   selectors can be corrected against real markup instead of guessed.
