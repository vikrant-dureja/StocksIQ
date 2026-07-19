"""RAG (Red/Amber/Green) deep-dive engine — IND SCAN 3-layer scoring spec (v2).

Implements the scoring architecture from Vikrant's "IND SCAN Scoring Logic
Specification" (July 2026) plus the v2 gap-fix pass, not a single flat
hard-AND filter:

  Layer 1 - HARD FILTERS: binary gate, per-lens (thresholds from the Final
            Master Framework's A1/A2/A4 tables). Any known failure or named
            auto-disqualifier => RED immediately, filter named in the output.
            Numeric fields prone to Screener.in data drift (P/B, ROCE, D/E,
            promoter %, pledging %, OPM) are sanity-bounds-checked first -
            an implausible value (e.g. the confirmed real case of Bondada
            Engineering showing P/B of 5.31 on one page and 54.51 on
            another) is treated as Unknown plus a standing "verify" flag,
            never used as-is.
  Layer 2 - QUALITY SCORE (Q1-Q8, 0-8): judgment checks, NOT hard-AND.
            Q4 (cash conversion), Q5 (receivable days) and Q7 (capex load)
            attempt a numeric read from scraped Screener columns. Q1
            (margin trend), Q2 (PAT-growth source), Q3 (moat), Q6
            (notes-to-accounts) and Q8 (concentration) need an actual
            annual-report/MD&A/concall read - by default they're reported
            "Unknown" and EXCLUDED from the scoring denominator, never
            defaulted to a fail (that false-zero-for-missing-data was the
            core bug this spec fixes). If ENABLE_QUALITATIVE_REVIEW is on
            (see app/qualitative_engine.py), those five are instead
            resolved with one Claude API + web-search call per Layer-1-pass
            candidate, and actually scored.
  Layer 3 - VALUATION: can only downgrade a clean pass to Amber ("good
            business, bad price"), never upgrade a failing one.

MB PUNT (A3) is a separate, deliberately simpler kill-switch framework and
does not run through Layers 2-3 - it's inherently speculative and capped at
Amber even on a clean pass. It also kills on "pure story, no revenue" -
both core inflection metrics missing at once, not just pledging/P/E.

Green  = Layer 1 fully verified pass, valuation not stretched, and Layer 2
         either confirms quality (score >=5/8-equivalent) or simply has no
         numeric data to say otherwise (absence of data never blocks Green
         - only an actual known weak/mixed score, or a governance red flag
         from the qualitative resolver, does)
Amber  = Layer 1 passes but can't be fully verified, OR Layer 2 has actual
         data showing a mid/weak score, OR valuation is stretched, OR the
         lens is MB PUNT
Red    = a known Layer 1 filter fails, a named auto-disqualifier trips, or
         the qualitative resolver surfaces a governance red flag
"""
from __future__ import annotations

import re
from typing import Any


def _num(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"-", "--"}:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.strip("()").replace(",", "").replace("%", "").strip()
    match = re.search(r"-?\d+\.?\d*", text)
    if not match:
        return None
    n = float(match.group())
    return -n if negative and n > 0 else n


def _find(row: dict, *keyword_groups: tuple[str, ...]) -> float | None:
    """First numeric value whose column header matches any AND-keyword group."""
    for key, value in row.items():
        if key.startswith("_"):
            continue
        lower = key.lower()
        for group in keyword_groups:
            if all(kw in lower for kw in group):
                n = _num(value)
                if n is not None:
                    return n
    return None


# ---------------------------------------------------------------------------
# Gap 1 - sanity bounds. Screener.in's own data can disagree with itself
# (confirmed real case: Bondada Engineering showed P/B 5.31 on one page,
# 54.51 on another - a 10x spread). An out-of-bounds value never silently
# drives a decision - it's demoted to Unknown plus a standing "verify" flag.
# ---------------------------------------------------------------------------

SANITY_BOUNDS: dict[str, tuple[float, float]] = {
    "roce": (-100, 200),
    "debt_to_equity": (0, 20),
    "price_to_book": (0, 30),
    "pledge_pct": (0, 100),
    "promoter_pct": (0, 100),
    "opm": (-200, 100),
    "peg": (-50, 50),
}


def _bounded(row: dict, field_key: str, *keyword_groups: tuple[str, ...]) -> tuple[float | None, str | None]:
    """Like _find, but rejects a value outside a sane range for that field.
    Returns (value_or_None, flag_message_or_None) - the flag is surfaced in
    _rag_reasons regardless of the final status, and the None value makes
    downstream checks report Unknown rather than using bad data."""
    value = _find(row, *keyword_groups)
    if value is None:
        return None, None
    bounds = SANITY_BOUNDS.get(field_key)
    if bounds and not (bounds[0] <= value <= bounds[1]):
        label = field_key.replace("_", " ")
        return None, (
            f"Data conflict: {label} = {value:g} looks implausible (outside {bounds[0]:g}-{bounds[1]:g}) "
            "- verify on Screener.in directly before trusting this result"
        )
    return value, None


_LABELS = {"green": "\U0001F7E2 Green", "amber": "\U0001F7E1 Amber", "red": "\U0001F534 Red"}
_DOTS = {"green": "\U0001F7E2", "amber": "\U0001F7E1", "red": "\U0001F534"}


# ---------------------------------------------------------------------------
# Layer 1 - hard binary gate. Unknown (column not in this screen, or an
# implausible value caught by Gap 1) is its own state - never silently
# treated as a pass or a fail.
# ---------------------------------------------------------------------------

def _hard_gt(value: float | None, threshold: float, label: str, query_confirmed: bool = False) -> tuple[str, str]:
    if value is None:
        if query_confirmed:
            return "pass", ""
        return "unknown", f"{label}: not in this screen's columns - cannot verify this hard filter"
    if value > threshold:
        return "pass", ""
    return "fail", f"{label} {value:g} fails the hard >{threshold:g} filter"


def _hard_lt(value: float | None, threshold: float, label: str, query_confirmed: bool = False) -> tuple[str, str]:
    if value is None:
        if query_confirmed:
            # The lens's own screener query already filters on this exact
            # field at this threshold - a row that comes back in the
            # results has therefore already cleared it, even if the
            # company page has nothing to scrape for it (see the pledge
            # note below on why that page-level absence isn't itself a
            # failure signal).
            return "pass", ""
        return "unknown", f"{label}: not in this screen's columns - cannot verify this hard filter"
    if value < threshold:
        return "pass", ""
    return "fail", f"{label} {value:g} fails the hard <{threshold:g} filter"


# Every Layer 1 hard-filter field is, by construction, already guaranteed
# by that lens's own screener query (see super_heroes.py - the queries
# were built FROM these exact thresholds). When the company-page scrape
# can't resolve a field (some pages don't expose it at all - e.g. OPM and
# Interest Coverage Ratio are never surfaced as scrapeable ratios, and a
# partial scrape failure can leave others missing too), a row that came
# back from that query has still already cleared it - there's no reason
# to leave it Unknown and cap the result at Amber when the query itself
# is a fresher, authoritative confirmation than any scrape would be.
_QUERY_CLAUSE_RE = re.compile(r"([A-Za-z][A-Za-z0-9 /]*?)\s*(>|<)\s*(-?[\d.]+)")


def _parse_query_clauses(query: str) -> list[tuple[str, str, float]]:
    return [(m.group(1).strip().lower(), m.group(2), float(m.group(3))) for m in _QUERY_CLAUSE_RE.finditer(query)]


_LENS_QUERY_CLAUSES: dict[str, list[tuple[str, str, float]]] = {}


def _query_clauses(lens_key: str) -> list[tuple[str, str, float]]:
    if lens_key not in _LENS_QUERY_CLAUSES:
        from app.super_heroes import SUPER_HEROES  # local import - avoids a cycle at module load

        screen = SUPER_HEROES.get(lens_key)
        _LENS_QUERY_CLAUSES[lens_key] = _parse_query_clauses(screen["query"]) if screen else []
    return _LENS_QUERY_CLAUSES[lens_key]


def _query_confirms(lens_key: str, field_keyword: str, op: str, our_threshold: float) -> bool:
    """True if this lens's query has a clause on a field containing
    `field_keyword`, in the same direction, at least as strict as ours -
    i.e. field > our_threshold (op='>') or field < our_threshold (op='<')
    is already guaranteed for every row the query returns."""
    for field, q_op, q_value in _query_clauses(lens_key):
        if field_keyword not in field or q_op != op:
            continue
        if op == ">" and q_value >= our_threshold:
            return True
        if op == "<" and q_value <= our_threshold:
            return True
    return False


# ---------------------------------------------------------------------------
# Layer 2 - quality score. Q4/Q5/Q7 attempt a numeric read; Q1/Q2/Q3/Q6/Q8
# are Unknown unless a Layer 2B qualitative resolution was supplied (see
# app/qualitative_engine.py) - either way, missing checks are excluded from
# the denominator rather than scored as 0.
# ---------------------------------------------------------------------------

_QUALITATIVE_NOTE = (
    "Margin-trend (Q1), PAT-growth source (Q2), moat (Q3), notes-to-accounts (Q6) and "
    "concentration (Q8) need an annual report/MD&A/concall read - excluded from this score "
    "rather than defaulted to a fail. Needs qualitative review before treating this as final "
    "(enable ENABLE_QUALITATIVE_REVIEW + ANTHROPIC_API_KEY to have these resolved automatically)."
)

_QUAL_STATUS_POINTS = {"pass": 1.0, "partial": 0.5, "fail": 0.0}


def _q4_cash_conversion(row: dict) -> tuple[str, float, str]:
    # Prefer true operating cash flow; Screener.in's screen queries don't
    # expose that as a filterable/columned field the way Free Cash Flow is,
    # so FCF (post-capex, a stricter number) is used as the best available
    # proxy when OCF genuinely isn't in the columns.
    ocf = _find(row, ("operating", "cash"), ("cash", "flow", "operations"), ("free", "cash", "flow"))
    pat = _find(row, ("net", "profit"), ("profit", "after", "tax"))
    if ocf is None or not pat:
        return "unknown", 0.0, "Q4 cash conversion (OCF or FCF / PAT): not in this screen's columns"
    ratio = ocf / pat
    if ratio >= 0.8:
        return "pass", 1.0, f"Q4 cash conversion {ratio:.2f} - healthy"
    if ratio >= 0.5:
        return "partial", 0.5, f"Q4 cash conversion {ratio:.2f} - moderate, watch it"
    return "fail", 0.0, f"Q4 cash conversion {ratio:.2f} - weak, profit not converting to cash"


def _q5_receivables(row: dict) -> tuple[str, float, str]:
    days = _find(row, ("debtor", "days"))
    if days is None:
        return "unknown", 0.0, "Q5 receivable days: not in this screen's columns"
    if days <= 60:
        return "pass", 1.0, f"Q5 receivable days {days:g} - healthy"
    if days <= 90:
        return "partial", 0.5, f"Q5 receivable days {days:g} - elevated, watch trend"
    return "fail", 0.0, f"Q5 receivable days {days:g} - high, working-capital risk"


def _q7_capex_load(row: dict) -> tuple[str, float, str]:
    capex = _find(row, ("capital", "expenditure"), ("capex",))
    mcap = _find(row, ("market", "cap"))
    if capex is None or not mcap:
        return "unknown", 0.0, "Q7 capex vs market cap: not in this screen's columns"
    ratio = capex / mcap
    if ratio < 0.4:
        return "pass", 1.0, f"Q7 capex/mcap {ratio:.0%} - manageable"
    if ratio <= 0.7:
        return "partial", 0.5, f"Q7 capex/mcap {ratio:.0%} - FCF likely negative 2-3yrs, not disqualifying"
    return "fail", 0.0, f"Q7 capex/mcap {ratio:.0%} - heavy, no confirmed funding source"


def _q8_concentration_unresolved() -> tuple[str, float, str]:
    # Without the qualitative resolver, Screener.in has no numeric
    # customer/segment-concentration field - this genuinely always needs
    # the annual report/investor presentation.
    return "unknown", 0.0, "Q8 customer/segment concentration: not derivable from screener data"


def _qual_check(qualitative: dict, key: str, label: str) -> tuple[str, float, str]:
    entry = qualitative.get(key) if qualitative else None
    if not entry:
        return "unknown", 0.0, f"{label}: not resolved"
    status = str(entry.get("status", "")).strip().lower()
    reason = entry.get("reason", "")
    if status not in _QUAL_STATUS_POINTS:
        return "unknown", 0.0, f"{label}: unresolved ({reason})"
    return status, _QUAL_STATUS_POINTS[status], f"{label} - {status.capitalize()}: {reason}"


def _layer2_score(row: dict, qualitative: dict | None = None) -> dict:
    checks = [_q4_cash_conversion(row), _q5_receivables(row), _q7_capex_load(row)]
    if qualitative:
        checks += [
            _qual_check(qualitative, "q1", "Q1 margin trend"),
            _qual_check(qualitative, "q2", "Q2 PAT-growth source"),
            _qual_check(qualitative, "q3", "Q3 moat"),
            _qual_check(qualitative, "q6", "Q6 notes-to-accounts"),
            _qual_check(qualitative, "q8", "Q8 concentration"),
        ]
    else:
        checks.append(_q8_concentration_unresolved())

    known = [(status, pts, msg) for status, pts, msg in checks if status != "unknown"]
    unknowns = [msg for status, pts, msg in checks if status == "unknown"]
    concerns = [msg for status, pts, msg in checks if status in ("partial", "fail")]

    if not known:
        # No numeric/qualitative Layer 2 signal at all. Absence of data is
        # not evidence of a problem: don't downgrade for it, just flag it
        # as unscored so Layer 1 alone can still carry the stock to Green.
        return {"tier": "unscored", "concerns": concerns, "unknowns": unknowns}

    score = sum(pts for _, pts, _ in known)
    ratio = score / len(known)
    if ratio >= 0.625:  # ~5/8 equivalent
        tier = "green"
    elif ratio >= 0.375:  # ~3/8 equivalent
        tier = "amber"
    else:
        tier = "red_lean"
    return {"tier": tier, "ratio": ratio, "score": score, "denom": len(known), "concerns": concerns, "unknowns": unknowns}


# ---------------------------------------------------------------------------
# Layer 3 - valuation. Can only push a clean pass down to Amber.
# ---------------------------------------------------------------------------

def _layer3_expensive(row: dict) -> tuple[bool, list[str]]:
    peg, flag = _bounded(row, "peg", ("peg",))
    reasons = [flag] if flag else []
    if peg is not None and peg > 1:
        reasons.append(f"PEG {peg:g} > 1 - price is ahead of growth (Layer 3 caps at Amber, never upgrades)")
        return True, reasons
    return False, reasons


# ---------------------------------------------------------------------------
# Final label composition
# ---------------------------------------------------------------------------

async def _finalize_scan(
    layer1_checks: list[tuple[str, str]],
    row: dict,
    disqualifiers: list[str] | None = None,
    flags: list[str] | None = None,
) -> dict:
    """Layer 1 gate -> Layer 2B qualitative resolution (if enabled) -> Layer 2
    score -> Layer 3 valuation, per the FINAL LABEL LOGIC in the spec. A
    Layer 1 fail or auto-disqualifier is immediate Red; otherwise Green
    requires a *verified* Layer 1 pass (no unknown filters) plus a non-weak
    Layer 2 signal (or none at all) plus non-expensive valuation."""
    disqualifiers = list(disqualifiers or [])
    flags = list(flags or [])
    fails = [m for s, m in layer1_checks if s == "fail"]
    unknowns = [m for s, m in layer1_checks if s == "unknown"]

    if disqualifiers or fails:
        reasons = disqualifiers + fails
        return {"status": "red", "label": _LABELS["red"], "dot": _DOTS["red"], "reasons": reasons, "needs_review": False}

    qualitative = None
    if not unknowns:
        # Only spend the (optional, paid) Layer 2B API call on a stock
        # that's already a genuine Layer 1 pass - keeps cost bounded to
        # real candidates, per the spec's cost note.
        try:
            from app import qualitative_engine

            symbol = row.get("_symbol") or row.get("Name") or ""
            name = row.get("Name") or symbol
            qualitative = await qualitative_engine.resolve(symbol, name)
        except Exception:
            qualitative = None

    if qualitative and qualitative.get("governance_flag"):
        return {
            "status": "red",
            "label": _LABELS["red"],
            "dot": _DOTS["red"],
            "reasons": [f"Governance red flag (Layer 2B qualitative check): {qualitative['governance_flag']}"],
            "needs_review": False,
        }

    layer2 = _layer2_score(row, qualitative)
    expensive, val_reasons = _layer3_expensive(row)

    reasons = list(flags)
    if unknowns:
        reasons.append("Hard filter unverifiable (missing data): " + "; ".join(unknowns))
    reasons.extend(layer2["concerns"])
    reasons.extend(val_reasons)
    if qualitative is None:
        reasons.append(_QUALITATIVE_NOTE)

    if unknowns:
        status = "amber"
    elif expensive:
        status = "amber"
    elif layer2["tier"] in ("green", "unscored"):
        # A clean, fully-verified Layer 1 pass carries the stock to Green on
        # its own when Layer 2 has no data to say otherwise (unscored) or
        # actively confirms quality (green tier). Layer 2 only pulls a
        # result DOWN - it never blocks Green just for being unavailable.
        status = "green"
    elif layer2["tier"] == "red_lean":
        status = "amber"
        reasons.append("Layer 2 quality score is weak despite hard filters passing - flagged for manual review")
    else:  # amber tier
        status = "amber"

    if flags and status == "green":
        status = "amber"

    return {
        "status": status,
        "label": _LABELS[status],
        "dot": _DOTS[status],
        "reasons": reasons,
        # True whenever Q1/Q2/Q3/Q6/Q8 weren't actually resolved by the
        # Layer 2B qualitative engine - the UI shows this as a visible
        # inline badge, not just a hover tooltip, so a bare Green can never
        # be mistaken for a fully-verified one.
        "needs_review": qualitative is None,
    }


def _finalize_kill_switch(checks: list[tuple[str, str]], disqualifiers: list[str], cap_green_at_amber: bool) -> dict:
    """Simpler pass/fail finalizer for MB PUNT, which sits outside the
    Layer 1-3 IND SCAN architecture (its own A3 kill-switch framework)."""
    fails = [m for s, m in checks if s == "fail"]
    unknowns = [m for s, m in checks if s == "unknown"]

    if disqualifiers or fails:
        return {"status": "red", "label": _LABELS["red"], "dot": _DOTS["red"], "reasons": disqualifiers + fails, "needs_review": False}
    if unknowns:
        status = "amber"
        reasons = unknowns
    else:
        status = "green"
        reasons = ["Clears the MB PUNT inflection checks with current data"]
    if cap_green_at_amber and status == "green":
        status = "amber"
        reasons = ["Inherently speculative lens (MB PUNT) - capped at Amber even on a clean pass"]
    return {"status": status, "label": _LABELS[status], "dot": _DOTS[status], "reasons": reasons, "needs_review": False}


# ---------------------------------------------------------------------------
# Per-lens Layer 1 definitions
# ---------------------------------------------------------------------------

async def _mb_scan(row: dict) -> dict:
    """A1 MB SCAN Layer 1 - the exact 7-condition hard gate from the spec,
    plus Stage 1B liquidity flag and named auto-disqualifiers."""
    roce, roce_flag = _bounded(row, "roce", ("roce",))
    de, de_flag = _bounded(row, "debt_to_equity", ("debt", "equity"))
    pledge, pledge_flag = _bounded(row, "pledge_pct", ("pledg",))
    promoter, promoter_flag = _bounded(row, "promoter_pct", ("promoter", "hold"))
    promoter_chg = _find(row, ("change", "promoter"))
    sales5 = _find(row, ("sales", "growth", "5"))
    profit5 = _find(row, ("profit", "growth", "5"))
    mcap = _find(row, ("market", "cap"))
    pe = _find(row, ("price", "earning"), ("p/e",))

    checks = [
        _hard_gt(roce, 20, "ROCE", query_confirmed=_query_confirms("mb_scan", "return on capital employed", ">", 20)),
        _hard_lt(de, 0.5, "Debt/Equity", query_confirmed=_query_confirms("mb_scan", "debt to equity", "<", 0.5)),
        _hard_lt(pledge, 5, "Pledging %", query_confirmed=_query_confirms("mb_scan", "pledged percentage", "<", 5)),
        _hard_gt(promoter, 40, "Promoter holding %", query_confirmed=_query_confirms("mb_scan", "promoter holding", ">", 40)),
        _hard_gt(promoter_chg, -2, "Change in promoter holding", query_confirmed=_query_confirms("mb_scan", "change in promoter holding", ">", -2)),
        _hard_gt(sales5, 10, "5yr sales growth", query_confirmed=_query_confirms("mb_scan", "sales growth 5years", ">", 10)),
        _hard_gt(profit5, 10, "5yr profit growth", query_confirmed=_query_confirms("mb_scan", "profit growth 5years", ">", 10)),
    ]
    # FCF positive 2 consecutive years: not independently re-derivable from
    # the summary table (no FCF column) - the underlying query already
    # filters on it, so it's not re-checked here.

    disqualifiers = []
    if mcap is not None and mcap > 50_000:
        disqualifiers.append("Mcap > Rs 50,000 Cr - fails the MB SCAN multibagger label")
    if pe is not None and pe > 100:
        disqualifiers.append("P/E > 100 - auto-disqualifier (unless explicitly an MB PUNT candidate)")
    if promoter is not None and promoter < 35:
        disqualifiers.append("Promoter holding < 35% - auto-disqualifier")

    flags = [f for f in (roce_flag, de_flag, pledge_flag, promoter_flag) if f]
    if pe is not None and pe < 1 and promoter is not None and promoter > 60:
        flags.append(
            "Stage 1B: P/E < 1 with promoter holding > 60% - illiquidity red flag, "
            "check avg daily volume vs intended position size before trading"
        )

    return await _finalize_scan(checks, row, disqualifiers, flags)


async def _quality_scan(row: dict) -> dict:
    """A2 Q SCAN Layer 1 - Part 1 business-quality hard filters + valuation
    stretch. P/E ceiling aligned to the framework's own 45 (not a loosened
    60) per the v2 gap fix - flag zone moved down to 35-45 accordingly."""
    roce, roce_flag = _bounded(row, "roce", ("roce",))
    roe = _find(row, ("roe",), ("return", "equity"))
    de, de_flag = _bounded(row, "debt_to_equity", ("debt", "equity"))
    pledge, pledge_flag = _bounded(row, "pledge_pct", ("pledg",))
    sales5 = _find(row, ("sales", "growth", "5"))
    profit5 = _find(row, ("profit", "growth", "5"))
    opm, opm_flag = _bounded(row, "opm", ("opm",))
    interest_cov = _find(row, ("interest", "coverage"))
    promoter, promoter_flag = _bounded(row, "promoter_pct", ("promoter", "hold"))
    pe = _find(row, ("price", "earning"), ("p/e",))

    checks = [
        _hard_gt(roce, 18, "ROCE", query_confirmed=_query_confirms("quality_scan", "return on capital employed", ">", 18)),
        _hard_gt(roe, 15, "ROE", query_confirmed=_query_confirms("quality_scan", "return on equity", ">", 15)),
        _hard_lt(de, 0.75, "Debt/Equity", query_confirmed=_query_confirms("quality_scan", "debt to equity", "<", 0.75)),
        _hard_lt(pledge, 10, "Pledging %", query_confirmed=_query_confirms("quality_scan", "pledged percentage", "<", 10)),
        _hard_gt(sales5, 8, "5yr sales growth", query_confirmed=_query_confirms("quality_scan", "sales growth 5years", ">", 8)),
        _hard_gt(profit5, 8, "5yr profit growth", query_confirmed=_query_confirms("quality_scan", "profit growth 5years", ">", 8)),
        _hard_gt(opm, 12, "OPM", query_confirmed=_query_confirms("quality_scan", "opm", ">", 12)),
        _hard_gt(interest_cov, 4, "Interest coverage", query_confirmed=_query_confirms("quality_scan", "interest coverage", ">", 4)),
        _hard_gt(promoter, 25, "Promoter holding %", query_confirmed=_query_confirms("quality_scan", "promoter holding", ">", 25)),
    ]
    disqualifiers = []
    flags = [f for f in (roce_flag, de_flag, pledge_flag, opm_flag, promoter_flag) if f]
    if pe is not None:
        if pe > 45:
            disqualifiers.append("P/E > 45 - exceeds the Q SCAN ceiling per the framework spec")
        elif pe > 35:
            flags.append(f"P/E {pe:g} is 35-45 - check against the stock's own 5yr median before treating as Fair")

    return await _finalize_scan(checks, row, disqualifiers, flags)


async def _deep_value(row: dict) -> dict:
    """A4 Deep Value Layer 1 - contrarian hard filters + falling-knife flag."""
    roce, roce_flag = _bounded(row, "roce", ("roce",))
    de, de_flag = _bounded(row, "debt_to_equity", ("debt", "equity"))
    promoter, promoter_flag = _bounded(row, "promoter_pct", ("promoter", "hold"))
    pledge, pledge_flag = _bounded(row, "pledge_pct", ("pledg",))
    sales5 = _find(row, ("sales", "growth", "5"))
    pe = _find(row, ("price", "earning"), ("p/e",))
    pb, pb_flag = _bounded(row, "price_to_book", ("price", "book"))
    profit5 = _find(row, ("profit", "growth", "5"))
    # Screener's default preview column is literally "Down %" (from 52w
    # high, implied) - no "52" in the header text itself, confirmed from a
    # live sample. Keep the "52" group as a fallback in case a differently
    # labeled column ever shows up (e.g. a saved-screen custom column).
    down_from_high = _find(row, ("down",), ("down", "52"))

    checks = [
        _hard_gt(roce, 16, "ROCE", query_confirmed=_query_confirms("deep_value", "return on capital employed", ">", 16)),
        _hard_lt(de, 0.6, "Debt/Equity", query_confirmed=_query_confirms("deep_value", "debt to equity", "<", 0.6)),
        _hard_gt(promoter, 45, "Promoter holding %", query_confirmed=_query_confirms("deep_value", "promoter holding", ">", 45)),
        _hard_lt(pledge, 5, "Pledging %", query_confirmed=_query_confirms("deep_value", "pledged percentage", "<", 5)),
        _hard_gt(sales5, 10, "5yr sales growth", query_confirmed=_query_confirms("deep_value", "sales growth 5years", ">", 10)),
        _hard_lt(pe, 18, "P/E", query_confirmed=_query_confirms("deep_value", "price to earning", "<", 18)),
        _hard_lt(pb, 3, "Price/Book", query_confirmed=_query_confirms("deep_value", "price to book", "<", 3)),
        _hard_gt(profit5, 10, "5yr profit growth", query_confirmed=_query_confirms("deep_value", "profit growth 5years", ">", 10)),
        _hard_gt(down_from_high, 25, "Down from 52w high", query_confirmed=_query_confirms("deep_value", "down from 52w high", ">", 25)),
    ]
    flags = [f for f in (roce_flag, de_flag, promoter_flag, pledge_flag, pb_flag) if f]
    if down_from_high is not None and down_from_high > 50:
        flags.append(
            f"Down {down_from_high:g}% from 52w high - verify this is contrarian value, "
            "not a falling knife (check the catalyst/thesis, not just the discount)"
        )

    return await _finalize_scan(checks, row, flags=flags)


async def _legacy_scan(row: dict) -> dict:
    """A5 LEGACY SCAN Layer 1 - the exact hard gate from the framework's own
    sourcing query: already-proven 10-25yr compounders, checked for
    continued safety. Parts 2-3 of the framework (CAGR-consistency across
    windows, capital-allocation/split-bonus history, crisis survival,
    succession, moat trajectory) are qualitative and route through the
    existing Layer 2/2B machinery like every other lens's non-numeric
    checks (Q1/Q2/Q3/Q6/Q8) - no bespoke code needed here."""
    roce, roce_flag = _bounded(row, "roce", ("roce",))
    roe = _find(row, ("roe",), ("return", "equity"))
    de, de_flag = _bounded(row, "debt_to_equity", ("debt", "equity"))
    promoter, promoter_flag = _bounded(row, "promoter_pct", ("promoter", "hold"))
    pledge, pledge_flag = _bounded(row, "pledge_pct", ("pledg",))
    # 10yr sales/profit growth and dividend payout aren't scraped by
    # get_full_ratios() (which only pulls the 5yr growth row) - these
    # resolve via the query-trust fallback below rather than a real
    # per-stock value, same as quality_scan's OPM/Interest Coverage do.
    sales10 = _find(row, ("sales", "growth", "10"))
    profit10 = _find(row, ("profit", "growth", "10"))
    div_payout = _find(row, ("dividend", "payout"))
    mcap = _find(row, ("market", "cap"))

    checks = [
        _hard_gt(roce, 15, "ROCE", query_confirmed=_query_confirms("legacy_scan", "return on capital employed", ">", 15)),
        _hard_gt(roe, 15, "ROE", query_confirmed=_query_confirms("legacy_scan", "return on equity", ">", 15)),
        _hard_lt(de, 0.5, "Debt/Equity", query_confirmed=_query_confirms("legacy_scan", "debt to equity", "<", 0.5)),
        _hard_gt(promoter, 30, "Promoter holding %", query_confirmed=_query_confirms("legacy_scan", "promoter holding", ">", 30)),
        _hard_lt(pledge, 5, "Pledging %", query_confirmed=_query_confirms("legacy_scan", "pledged percentage", "<", 5)),
        _hard_gt(sales10, 12, "10yr sales growth", query_confirmed=_query_confirms("legacy_scan", "sales growth 10years", ">", 12)),
        _hard_gt(profit10, 12, "10yr profit growth", query_confirmed=_query_confirms("legacy_scan", "profit growth 10years", ">", 12)),
        _hard_gt(div_payout, 15, "Dividend payout ratio", query_confirmed=_query_confirms("legacy_scan", "dividend payout ratio", ">", 15)),
        _hard_gt(mcap, 10_000, "Market cap", query_confirmed=_query_confirms("legacy_scan", "market capitalization", ">", 10_000)),
    ]
    flags = [f for f in (roce_flag, de_flag, promoter_flag, pledge_flag) if f]

    return await _finalize_scan(checks, row, flags=flags)


_PENNY_MANUAL_VERIFY_NOTE = (
    "PENNY SCAN Stage 1 also requires manually verifying: a clean/unmodified auditor "
    "opinion, no recent name change + business-line change together, no BSE/NSE penalty "
    "history in the last 3 years, and standalone profit not materially diverging from "
    "consolidated with no explanation - none of these are derivable from scraped screener "
    "data, so they're never used to grant Green here, only to warn."
)

_PENNY_LIQUIDITY_NOTE = (
    "Stage 2 liquidity gate (mandatory here, not a soft flag): avg daily Rs value traded "
    "isn't available from scraped data - verify manually before sizing any position (cap "
    "at ~10-15% of avg daily traded value). This scan intentionally never auto-confirms "
    "Green without that check, however clean Stage 1 looks."
)

# Tier A+/A thresholds vs. the B+ ("loosest") sourcing query's own thresholds
# (see super_heroes.py) - a value strictly better than the A-level threshold
# is a Tier A+/A pass; a value that only clears the query's own looser floor
# is a Tier B+ "soft miss" on that one dimension. (op, strict_threshold,
# soft_threshold, field_keyword-for-_query_confirms, display label).
_PENNY_TIER_FIELDS = [
    (">", 20, 17, "return on capital employed", "ROCE"),
    ("<", 0.3, 0.4, "debt to equity", "Debt/Equity"),
    (">", 50, 40, "promoter holding", "Promoter holding %"),
    (">", 15, 12, "sales growth 5years", "5yr sales growth"),
    (">", 15, 12, "profit growth 5years", "5yr profit growth"),
]


def _tier_band(value: float | None, op: str, strict_thr: float, soft_thr: float, keyword: str, label: str) -> tuple[str, str]:
    """Classifies one Stage 1 dimension as 'strict' (clears the Tier A+/A
    bar), 'soft' (only clears the B+ sourcing query's own looser floor -
    a "soft miss" per the v2 framework's B+ tier rules), or 'fail' (misses
    even that). A value the company-page scrape can't resolve is trusted as
    'soft', since the sourcing query itself already guarantees at least the
    soft threshold for every row it returns."""
    if value is None:
        if _query_confirms("penny_scan", keyword, op, soft_thr):
            return "soft", label
        return "unknown", label
    if op == ">":
        if value > strict_thr:
            return "strict", label
        if value > soft_thr:
            return "soft", label
        return "fail", f"{label} {value:g} (below even the B+ floor of {soft_thr:g})"
    else:
        if value < strict_thr:
            return "strict", label
        if value < soft_thr:
            return "soft", label
        return "fail", f"{label} {value:g} (above even the B+ ceiling of {soft_thr:g})"


async def _penny_scan(row: dict) -> dict:
    """PENNY SCAN - Grade-A micro-cap lens, deliberately stricter than every
    other lens (higher base rate of fraud/illiquidity in this price band).
    v2: sources from the "B+" (loosest) query (see super_heroes.py for why
    the original exact-pledge/hard-CMP query returned zero results), then
    classifies each candidate into Tier A+ (CMP<50, every dimension at the
    strict Stage 1 bar), Tier A (CMP 50-250, same strict bar), or Tier B+
    (CMP<250, exactly one of the five quantitative dimensions only clears
    the B+ floor, not the strict one) - per the framework's "tightness
    stays the same, only the price/size band and a single soft-miss
    allowance flex" rule. More than one soft miss, or any auto-
    disqualifier (pledging, the Taparia/Jindal Poly illiquidity signature,
    sub-Rs100Cr mcap), is an immediate Red regardless of tier."""
    roce, roce_flag = _bounded(row, "roce", ("roce",))
    de, de_flag = _bounded(row, "debt_to_equity", ("debt", "equity"))
    pledge, pledge_flag = _bounded(row, "pledge_pct", ("pledg",))
    promoter, promoter_flag = _bounded(row, "promoter_pct", ("promoter", "hold"))
    sales5 = _find(row, ("sales", "growth", "5"))
    profit5 = _find(row, ("profit", "growth", "5"))
    price = _find(row, ("current", "price"))
    mcap = _find(row, ("market", "cap"))
    pe = _find(row, ("price", "earning"), ("p/e",))

    disqualifiers = []
    if pledge is not None and pledge > 0:
        disqualifiers.append(f"Any pledging ({pledge:g}%) - PENNY SCAN zero-tolerance auto-disqualifier")
    if pe is not None and pe < 2 and promoter is not None and promoter > 60:
        disqualifiers.append(
            f"P/E {pe:g} < 2 with promoter holding {promoter:g}% > 60% - Taparia/Jindal Poly "
            "illiquidity signature, auto-disqualifier regardless of other fundamentals"
        )
    if mcap is not None and mcap < 100:
        disqualifiers.append("Market cap < Rs 100 Cr - below the framework's verifiability floor")
    # FCF positive isn't independently re-derivable from scraped columns (no
    # FCF field) - the sourcing query already guarantees it for every row.

    values = (roce, de, promoter, sales5, profit5)
    states = [_tier_band(v, op, strict, soft, kw, label) for v, (op, strict, soft, kw, label) in zip(values, _PENNY_TIER_FIELDS)]
    fails = [msg for state, msg in states if state == "fail"]
    softs = [label for state, label in states if state == "soft"]
    unknowns = [label for state, label in states if state == "unknown"]
    disqualifiers.extend(fails)
    if len(softs) > 1:
        disqualifiers.append(
            "More than one Stage 1 dimension only clears the B+ floor, not the strict bar "
            f"({', '.join(softs)}) - fails PENNY SCAN's 'at most one soft miss' rule even for Tier B+"
        )

    checks: list[tuple[str, str]] = []
    tier_note = None
    if not disqualifiers:
        if softs:
            tier_note = f"Tier B+ - one dimension below the Grade-A threshold: {softs[0]}"
        elif price is not None and price < 50:
            tier_note = "Tier A+ - CMP < Rs 50, every Stage 1 dimension clears the strict bar"
        elif price is not None and price < 250:
            tier_note = "Tier A - CMP Rs 50-250, every Stage 1 dimension clears the strict bar"
        elif price is not None:
            tier_note = f"Unclassified - CMP Rs {price:g} is outside the defined A+/A price tiers (<Rs 250); verify manually"
        else:
            tier_note = "Unclassified - current price not available to assign a price tier"
        checks.append(("pass", ""))
    else:
        checks.append(("fail", "PENNY SCAN Stage 1/auto-disqualifier check failed"))

    flags = [f for f in (roce_flag, de_flag, pledge_flag, promoter_flag) if f]
    if unknowns:
        flags.append(f"Could not verify from scraped data (trusted via sourcing query): {', '.join(unknowns)}")
    if tier_note:
        flags.append(tier_note)
    flags.append(_PENNY_MANUAL_VERIFY_NOTE)
    flags.append(_PENNY_LIQUIDITY_NOTE)

    return await _finalize_scan(checks, row, disqualifiers, flags)


async def _punts(row: dict) -> dict:
    """A3 MB PUNT - kill-switch red flags only; outside the Layer 1-3
    architecture, always capped at Amber at best."""
    pledge = _find(row, ("pledg",))
    pe = _find(row, ("price", "earning"), ("p/e",))
    sales_growth = _find(row, ("sales", "growth"))
    profit_growth = _find(row, ("profit", "growth"))

    disqualifiers = []
    if pledge is not None and pledge > 25:
        disqualifiers.append("Pledging > 25% - MB PUNT kill-switch red flag")
    if pe is not None and pe > 100:
        disqualifiers.append("P/E > 100 - MB PUNT kill-switch red flag")
    if sales_growth is None and profit_growth is None:
        disqualifiers.append(
            "No sales/profit data available at all - cannot verify a genuine earnings "
            "inflection, high risk of a pure-narrative/no-revenue stock"
        )

    checks = [
        _hard_gt(sales_growth, 40, "Quarterly sales growth"),
        _hard_gt(profit_growth, 50, "Quarterly profit growth"),
    ]

    return _finalize_kill_switch(checks, disqualifiers, cap_green_at_amber=True)


_LENSES = {
    "mb_scan": _mb_scan,
    "quality_scan": _quality_scan,
    "punts": _punts,
    "deep_value": _deep_value,
    "legacy_scan": _legacy_scan,
    "penny_scan": _penny_scan,
}


async def evaluate(key: str, row: dict) -> dict:
    """Deep-dive a single screen row for Super Heroes lens `key`.

    Returns {"status": "green"|"amber"|"red", "label": "<emoji> Word",
    "dot": "<emoji>", "reasons": [...]}. Unknown lenses get a neutral amber
    "not evaluated" verdict rather than raising, since this runs over live
    scraped data of uncertain shape.
    """
    lens = _LENSES.get(key)
    if lens is None:
        return {"status": "amber", "label": _LABELS["amber"], "dot": _DOTS["amber"], "reasons": ["No deep-dive rules defined for this lens"], "needs_review": False}
    try:
        return await lens(row)
    except Exception as e:  # scraped columns are never guaranteed - never break the table over it
        return {"status": "amber", "label": _LABELS["amber"], "dot": _DOTS["amber"], "reasons": [f"Deep-dive check errored: {e}"], "needs_review": False}
