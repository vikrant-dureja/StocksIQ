# RAG Scoring Logic — exact reference (verify code changes against this)

This documents **exactly** what `app/rag_engine.py` does, field by field, so you can trace
any live result back to a specific line of logic. If a result still looks wrong after
reading this, the fix is almost always one of:

1. A column-header keyword match in `_find()` doesn't match what Screener.in actually
   named that column (see "How to verify against a real result" at the bottom).
2. A query in `app/fantastic_four.py` doesn't include a field this doc says is needed.

## Decision tree (current code, top to bottom)

```
1. Any Layer 1 hard filter KNOWN to fail?        -> RED (filter named)
2. Any named auto-disqualifier triggered?        -> RED (disqualifier named)
3. Any Layer 1 hard filter UNKNOWN (no column)?   -> AMBER ("hard filter unverifiable")
4. Layer 3: PEG > 1 (valuation stretched)?        -> AMBER
5. Layer 2 has real data AND scores weak/mixed?   -> AMBER
6. Otherwise (Layer 1 clean pass, not expensive,
   and Layer 2 either confirms quality OR has
   no data to say otherwise)                      -> GREEN
```

Step 6 is the important one: **having zero Layer 2 data does not block Green.** Only an
*actual* known weak signal (a real Layer 1 fail, a real expensive PEG, or a real weak Layer 2
score) pulls a result down. Absence of data is never treated as a negative signal — that was
the exact bug that made everything cap at Amber previously.

---

## Layer 1 — hard filters (binary gate, per lens)

Every check below calls `_find(row, keyword_groups)`, which scans the **actual column
headers** Screener.in returned for that query (lowercased) and looks for a header
containing every keyword in a group. If no header matches, the check is `unknown` —
not a silent pass or fail.

### `mb_scan` (MB Scan / Multibagger)

| # | Field | Keywords matched | Threshold |
|---|---|---|---|
| 1 | ROCE | `roce` | > 20 |
| 2 | Debt/Equity | `debt` + `equity` | < 0.5 |
| 3 | Pledging % | `pledg` | < 5 |
| 4 | Promoter holding % | `promoter` + `hold` | > 40 |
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

### `quality_scan` (Quality Scan)

| Field | Keywords | Threshold |
|---|---|---|
| ROCE | `roce` | > 18 |
| ROE | `roe`, or `return`+`equity` | > 15 |
| Debt/Equity | `debt`+`equity` | < 0.75 |
| Pledging % | `pledg` | < 10 |
| 5yr sales growth | `sales`+`growth`+`5` | > 8 |
| 5yr profit growth | `profit`+`growth`+`5` | > 8 |
| OPM | `opm` | > 12 |
| Interest coverage | `interest`+`coverage` | > 4 |
| Promoter holding % | `promoter`+`hold` | > 25 |

**Auto-disqualifier:** P/E > 60. **Flag:** P/E between 45 and 60 ("above Q Scan's 45
ceiling, check vs own 5yr median").

### `deep_value` (Deep Value)

| Field | Keywords | Threshold |
|---|---|---|
| ROCE | `roce` | > 16 |
| Debt/Equity | `debt`+`equity` | < 0.6 |
| Promoter holding % | `promoter`+`hold` | > 45 |
| Pledging % | `pledg` | < 5 |
| 5yr sales growth | `sales`+`growth`+`5` | > 10 |
| P/E | `price`+`earning`, or `p/e` | < 18 |
| Price/Book | `price`+`book` | < 3 |
| 5yr profit growth | `profit`+`growth`+`5` | > 10 |
| Down from 52w high | `down`+`52` | > 25 |

**Flag** (not a fail): down-from-high > 50% — "verify this is contrarian value, not a
falling knife."

### `punts` (MB Punt) — separate, simpler framework, no Layer 2/3

Kill-switches only, outside the Layer 1-3 architecture:
- Pledging (`pledg`) > 25 -> Red
- P/E (`price`+`earning`, or `p/e`) > 100 -> Red
- Otherwise checks quarterly sales growth (`sales`+`growth`) > 40 and profit growth
  (`profit`+`growth`) > 50 (unknown -> Amber, never Red)
- **Always capped at Amber even on a clean pass** — MB Punt is inherently speculative by
  the framework's own definition, this is deliberate, not a bug.

---

## Layer 2 — quality score (Q1-Q8)

Only fires if Layer 1 is a fully-verified pass (no unknowns) with no disqualifiers/fails.

| # | Check | Keywords | Derivable today? |
|---|---|---|---|
| Q1 | Margin trend (structural vs cyclical) | — | **Never** — needs annual report/MD&A read |
| Q2 | PAT-growth source (revenue/margin vs one-off) | — | **Never** — needs concall/filings read |
| Q3 | Moat (nameable competitive advantage) | — | **Never** — needs qualitative read |
| Q4 | Cash conversion, OCF ÷ PAT | `operating`+`cash`, PAT via `net`+`profit` | Only if an OCF column exists — **no current query includes one**, so always Unknown in practice |
| Q5 | Receivable days | `debtor`+`days` | Only `mb_scan`'s query includes this field |
| Q6 | Notes-to-accounts (contingent liabilities etc) | — | **Never** — needs filings read |
| Q7 | Capex vs market cap | `capital`+`expenditure`/`capex`, `market`+`cap` | **No current query includes a capex field** — always Unknown |
| Q8 | Customer/segment concentration | — | **Never** — Screener has no such numeric field at all |

Scoring for the 4 that *can* resolve: Pass = 1pt, Partial = 0.5pt, Fail = 0pt. Ratio =
score ÷ (number of checks that resolved, i.e. excluding Unknowns).

- ratio ≥ 0.625 -> tier `green`
- ratio ≥ 0.375 -> tier `amber`
- ratio < 0.375 -> tier `red_lean` (still shows as Amber in the final label, flagged
  "weak despite hard filters passing")
- **zero checks resolved at all** -> tier `unscored` — does **not** downgrade Green

In today's four queries, realistically: `quality_scan` and `deep_value` will *always* be
`unscored` (no debtor days/OCF/capex columns exist for those queries at all). `mb_scan`
can get a real `Q5` reading since its query includes `Debtor days < 60`.

---

## Layer 3 — valuation

Only check implemented: PEG (`peg`) > 1 -> stretched, caps a clean pass at Amber. (P/E vs
the stock's own 3-year median from the framework isn't implemented — that needs historical
P/E data this app doesn't scrape.)

---

## Known, deliberate limitations (not bugs)

- Q1/Q2/Q3/Q6/Q8 will **always** read Unknown — there is no numeric Screener.in field for
  any of them. A "needs qualitative review" note is always attached to every result's hover
  tooltip for this reason, regardless of the final color.
- MB Punt is always capped at Amber at best, by design.
- Any single stock can only reach Green through Layer 1 + (optionally) Layer 2/3 — it can
  never be upgraded past what Layer 1 allows.

## How to verify against a real result

1. Hit `/api/fantastic-four/mb_scan?refresh=true` (or any lens) on the running app.
2. Pick one stock row and list its actual column keys (everything not starting with `_`).
3. For each Layer 1 field in the tables above, check the exact header text Screener.in
   used and confirm it contains the keyword group listed. If a real header doesn't contain
   the expected keywords, that's a live bug to report — e.g. if Screener renders "Debt to
   equity" as something not containing both "debt" and "equity", `_find()` will miss it and
   report that filter Unknown.
4. Cross-check the row's `_rag_reasons` field (the hover tooltip text) against the
   thresholds above — every fail/disqualifier/flag should trace to a specific line in this
   doc.
