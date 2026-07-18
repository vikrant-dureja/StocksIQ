"""RAG (Red/Amber/Green) deep-dive engine — IND SCAN 3-layer scoring spec.

Implements the scoring architecture from Vikrant's "IND SCAN Scoring Logic
Specification" (July 2026), not a single flat hard-AND filter:

  Layer 1 - HARD FILTERS: binary gate, per-lens (thresholds from the Final
            Master Framework's A1/A2/A4 tables). Any known failure or named
            auto-disqualifier => RED immediately, filter named in the output.
  Layer 2 - QUALITY SCORE (Q1-Q8, 0-8): judgment checks, NOT hard-AND.
            Only Q4 (cash conversion), Q5 (receivable days), Q7 (capex load)
            and Q8 (concentration) are derivable from scraped Screener
            columns. Q1 (margin trend), Q2 (PAT-growth source), Q3 (moat)
            and Q6 (notes-to-accounts) need an annual-report/MD&A/concall
            read this app cannot do - they are reported "Unknown" and
            EXCLUDED from the scoring denominator, never defaulted to a
            fail. That false-zero-for-missing-data is the exact bug this
            spec was written to fix (it caps every stock at Amber otherwise
            - see Layer2B in the spec).
  Layer 3 - VALUATION: can only downgrade a clean pass to Amber ("good
            business, bad price"), never upgrade a failing one.

MB PUNT (A3) is a separate, deliberately simpler kill-switch framework and
does not run through Layers 2-3 - it's inherently speculative and capped at
Amber even on a clean pass.

Green  = Layer 1 fully verified pass, valuation not stretched, and Layer 2
         either confirms quality (score >=5/8-equivalent) or simply has no
         numeric data to say otherwise (absence of data never blocks Green
         - only an actual known weak/mixed score does)
Amber  = Layer 1 passes but can't be fully verified, OR Layer 2 has actual
         data showing a mid/weak score, OR valuation is stretched, OR the
         lens is MB PUNT
Red    = a known Layer 1 filter fails, or a named auto-disqualifier trips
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


_LABELS = {"green": "\U0001F7E2 Green", "amber": "\U0001F7E1 Amber", "red": "\U0001F534 Red"}
_DOTS = {"green": "\U0001F7E2", "amber": "\U0001F7E1", "red": "\U0001F534"}


# ---------------------------------------------------------------------------
# Layer 1 - hard binary gate. Unknown (column not in this screen) is its own
# state - never silently treated as a pass or a fail.
# ---------------------------------------------------------------------------

def _hard_gt(value: float | None, threshold: float, label: str) -> tuple[str, str]:
    if value is None:
        return "unknown", f"{label}: not in this screen's columns - cannot verify this hard filter"
    if value > threshold:
        return "pass", ""
    return "fail", f"{label} {value:g} fails the hard >{threshold:g} filter"


def _hard_lt(value: float | None, threshold: float, label: str) -> tuple[str, str]:
    if value is None:
        return "unknown", f"{label}: not in this screen's columns - cannot verify this hard filter"
    if value < threshold:
        return "pass", ""
    return "fail", f"{label} {value:g} fails the hard <{threshold:g} filter"


# ---------------------------------------------------------------------------
# Layer 2 - quality score. Q4/Q5/Q7/Q8 attempt a numeric read; Q1/Q2/Q3/Q6
# are always Unknown here (need a qualitative read this app can't do) and
# are excluded from the denominator rather than scored as 0.
# ---------------------------------------------------------------------------

_QUALITATIVE_NOTE = (
    "Margin-trend (Q1), PAT-growth source (Q2), moat (Q3) and notes-to-accounts (Q6) "
    "need an annual report/MD&A/concall read - excluded from this score rather than "
    "defaulted to a fail. Needs qualitative review before treating this as final."
)


def _q4_cash_conversion(row: dict) -> tuple[str, float, str]:
    ocf = _find(row, ("operating", "cash"), ("cash", "flow", "operations"))
    pat = _find(row, ("net", "profit"), ("profit", "after", "tax"))
    if ocf is None or not pat:
        return "unknown", 0.0, "Q4 cash conversion (OCF/PAT): not in this screen's columns"
    ratio = ocf / pat
    if ratio >= 0.8:
        return "pass", 1.0, f"Q4 cash conversion OCF/PAT {ratio:.2f} - healthy"
    if ratio >= 0.5:
        return "partial", 0.5, f"Q4 cash conversion OCF/PAT {ratio:.2f} - moderate, watch it"
    return "fail", 0.0, f"Q4 cash conversion OCF/PAT {ratio:.2f} - weak, profit not converting to cash"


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


def _q8_concentration(row: dict) -> tuple[str, float, str]:
    # Screener.in has no numeric customer/segment-concentration field -
    # this genuinely needs the annual report/investor presentation, always.
    return "unknown", 0.0, "Q8 customer/segment concentration: not derivable from screener data"


def _layer2_score(row: dict) -> dict:
    numeric = [_q4_cash_conversion(row), _q5_receivables(row), _q7_capex_load(row), _q8_concentration(row)]
    known = [(status, pts, msg) for status, pts, msg in numeric if status != "unknown"]
    unknowns = [msg for status, pts, msg in numeric if status == "unknown"]
    concerns = [msg for status, pts, msg in numeric if status in ("partial", "fail")]

    if not known:
        # No numeric Layer 2 signal at all (common - most lenses have no
        # OCF/capex/concentration columns to read). Absence of data is not
        # evidence of a problem: don't downgrade for it, just flag it as
        # unscored so Layer 1 alone can still carry the stock to Green.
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
    peg = _find(row, ("peg",))
    if peg is not None and peg > 1:
        return True, [f"PEG {peg:g} > 1 - price is ahead of growth (Layer 3 caps at Amber, never upgrades)"]
    return False, []


# ---------------------------------------------------------------------------
# Final label composition
# ---------------------------------------------------------------------------

def _finalize_scan(
    layer1_checks: list[tuple[str, str]],
    row: dict,
    disqualifiers: list[str] | None = None,
    flags: list[str] | None = None,
) -> dict:
    """Layer 1 gate -> Layer 2 score -> Layer 3 valuation, per the FINAL LABEL
    LOGIC in the spec. A Layer 1 fail or auto-disqualifier is immediate Red;
    otherwise Green requires a *verified* Layer 1 pass (no unknown filters)
    plus a Layer 2 score >=5/8-equivalent plus non-expensive valuation."""
    disqualifiers = disqualifiers or []
    flags = list(flags or [])
    fails = [m for s, m in layer1_checks if s == "fail"]
    unknowns = [m for s, m in layer1_checks if s == "unknown"]

    if disqualifiers or fails:
        reasons = disqualifiers + fails
        return {"status": "red", "label": _LABELS["red"], "dot": _DOTS["red"], "reasons": reasons}

    layer2 = _layer2_score(row)
    expensive, val_reasons = _layer3_expensive(row)

    reasons = list(flags)
    if unknowns:
        reasons.append("Hard filter unverifiable (missing data): " + "; ".join(unknowns))
    reasons.extend(layer2["concerns"])
    reasons.extend(val_reasons)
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

    return {"status": status, "label": _LABELS[status], "dot": _DOTS[status], "reasons": reasons}


def _finalize_kill_switch(checks: list[tuple[str, str]], disqualifiers: list[str], cap_green_at_amber: bool) -> dict:
    """Simpler pass/fail finalizer for MB PUNT, which sits outside the
    Layer 1-3 IND SCAN architecture (its own A3 kill-switch framework)."""
    fails = [m for s, m in checks if s == "fail"]
    unknowns = [m for s, m in checks if s == "unknown"]

    if disqualifiers or fails:
        return {"status": "red", "label": _LABELS["red"], "dot": _DOTS["red"], "reasons": disqualifiers + fails}
    if unknowns:
        status = "amber"
        reasons = unknowns
    else:
        status = "green"
        reasons = ["Clears the MB PUNT inflection checks with current data"]
    if cap_green_at_amber and status == "green":
        status = "amber"
        reasons = ["Inherently speculative lens (MB PUNT) - capped at Amber even on a clean pass"]
    return {"status": status, "label": _LABELS[status], "dot": _DOTS[status], "reasons": reasons}


# ---------------------------------------------------------------------------
# Per-lens Layer 1 definitions
# ---------------------------------------------------------------------------

def _mb_scan(row: dict) -> dict:
    """A1 MB SCAN Layer 1 - the exact 7-condition hard gate from the spec,
    plus Stage 1B liquidity flag and named auto-disqualifiers."""
    roce = _find(row, ("roce",))
    de = _find(row, ("debt", "equity"))
    pledge = _find(row, ("pledg",))
    promoter = _find(row, ("promoter", "hold"))
    promoter_chg = _find(row, ("change", "promoter"))
    sales5 = _find(row, ("sales", "growth", "5"))
    profit5 = _find(row, ("profit", "growth", "5"))
    mcap = _find(row, ("market", "cap"))
    pe = _find(row, ("price", "earning"), ("p/e",))

    checks = [
        _hard_gt(roce, 20, "ROCE"),
        _hard_lt(de, 0.5, "Debt/Equity"),
        _hard_lt(pledge, 5, "Pledging %"),
        _hard_gt(promoter, 40, "Promoter holding %"),
        _hard_gt(promoter_chg, -2, "Change in promoter holding"),
        _hard_gt(sales5, 10, "5yr sales growth"),
        _hard_gt(profit5, 10, "5yr profit growth"),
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

    flags = []
    if pe is not None and pe < 1 and promoter is not None and promoter > 60:
        flags.append(
            "Stage 1B: P/E < 1 with promoter holding > 60% - illiquidity red flag, "
            "check avg daily volume vs intended position size before trading"
        )

    return _finalize_scan(checks, row, disqualifiers, flags)


def _quality_scan(row: dict) -> dict:
    """A2 Q SCAN Layer 1 - Part 1 business-quality hard filters + valuation stretch."""
    roce = _find(row, ("roce",))
    roe = _find(row, ("roe",), ("return", "equity"))
    de = _find(row, ("debt", "equity"))
    pledge = _find(row, ("pledg",))
    sales5 = _find(row, ("sales", "growth", "5"))
    profit5 = _find(row, ("profit", "growth", "5"))
    opm = _find(row, ("opm",))
    interest_cov = _find(row, ("interest", "coverage"))
    promoter = _find(row, ("promoter", "hold"))
    pe = _find(row, ("price", "earning"), ("p/e",))

    checks = [
        _hard_gt(roce, 18, "ROCE"),
        _hard_gt(roe, 15, "ROE"),
        _hard_lt(de, 0.75, "Debt/Equity"),
        _hard_lt(pledge, 10, "Pledging %"),
        _hard_gt(sales5, 8, "5yr sales growth"),
        _hard_gt(profit5, 8, "5yr profit growth"),
        _hard_gt(opm, 12, "OPM"),
        _hard_gt(interest_cov, 4, "Interest coverage"),
        _hard_gt(promoter, 25, "Promoter holding %"),
    ]
    disqualifiers = []
    flags = []
    if pe is not None:
        if pe > 60:
            disqualifiers.append("P/E > 60 - valuation stretch well beyond Q SCAN's 45 ceiling")
        elif pe > 45:
            flags.append(f"P/E {pe:g} is above the Q SCAN 45 ceiling - check vs own 5yr median")

    return _finalize_scan(checks, row, disqualifiers, flags)


def _deep_value(row: dict) -> dict:
    """A4 Deep Value Layer 1 - contrarian hard filters + falling-knife flag."""
    roce = _find(row, ("roce",))
    de = _find(row, ("debt", "equity"))
    promoter = _find(row, ("promoter", "hold"))
    pledge = _find(row, ("pledg",))
    sales5 = _find(row, ("sales", "growth", "5"))
    pe = _find(row, ("price", "earning"), ("p/e",))
    pb = _find(row, ("price", "book"))
    profit5 = _find(row, ("profit", "growth", "5"))
    down_from_high = _find(row, ("down", "52"))

    checks = [
        _hard_gt(roce, 16, "ROCE"),
        _hard_lt(de, 0.6, "Debt/Equity"),
        _hard_gt(promoter, 45, "Promoter holding %"),
        _hard_lt(pledge, 5, "Pledging %"),
        _hard_gt(sales5, 10, "5yr sales growth"),
        _hard_lt(pe, 18, "P/E"),
        _hard_lt(pb, 3, "Price/Book"),
        _hard_gt(profit5, 10, "5yr profit growth"),
        _hard_gt(down_from_high, 25, "Down from 52w high"),
    ]
    flags = []
    if down_from_high is not None and down_from_high > 50:
        flags.append(
            f"Down {down_from_high:g}% from 52w high - verify this is contrarian value, "
            "not a falling knife (check the catalyst/thesis, not just the discount)"
        )

    return _finalize_scan(checks, row, flags=flags)


def _punts(row: dict) -> dict:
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
}


def evaluate(key: str, row: dict) -> dict:
    """Deep-dive a single screen row for Fantastic Four lens `key`.

    Returns {"status": "green"|"amber"|"red", "label": "<emoji> Word",
    "dot": "<emoji>", "reasons": [...]}. Unknown lenses get a neutral amber
    "not evaluated" verdict rather than raising, since this runs over live
    scraped data of uncertain shape.
    """
    lens = _LENSES.get(key)
    if lens is None:
        return {"status": "amber", "label": _LABELS["amber"], "dot": _DOTS["amber"], "reasons": ["No deep-dive rules defined for this lens"]}
    try:
        return lens(row)
    except Exception as e:  # scraped columns are never guaranteed - never break the table over it
        return {"status": "amber", "label": _LABELS["amber"], "dot": _DOTS["amber"], "reasons": [f"Deep-dive check errored: {e}"]}
