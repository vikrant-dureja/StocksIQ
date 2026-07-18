"""RAG (Red/Amber/Green) deep-dive engine.

Re-applies the hard filters, auto-disqualifiers, and Stage 1B flags from
Vikrant's Final Master Framework (IND SCAN, per-lens sections A1-A4) to
each row a Fantastic Four screen already returned - so the badge reflects
today's numbers for that specific stock, not just "it matched the query
when Screener.in ran it". This is the quantitative slice of the
framework's Stage 1-3; the qualitative Stage 4 (annual report, concall,
shareholding trend) still needs a manual/Claude-assisted deep-dive - see
README.

Green  = clears every hard filter for its lens with room to spare
Amber  = passes but borderline on a filter, missing data to verify one,
         or trips a named risk flag (e.g. Stage 1B illiquidity)
Red    = fails a hard filter or trips a named auto-disqualifier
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


def _gt(value: float | None, threshold: float, label: str, near: float = 0.1) -> tuple[str, str]:
    if value is None:
        return "unknown", f"{label}: not in this screen's columns"
    if value <= threshold:
        return "fail", f"{label} {value:g} does not clear the >{threshold:g} filter"
    if value - threshold <= abs(threshold) * near:
        return "borderline", f"{label} {value:g} is only just above the {threshold:g} filter"
    return "pass", ""


def _lt(value: float | None, threshold: float, label: str, near: float = 0.1) -> tuple[str, str]:
    if value is None:
        return "unknown", f"{label}: not in this screen's columns"
    if value >= threshold:
        return "fail", f"{label} {value:g} does not clear the <{threshold:g} filter"
    if threshold - value <= abs(threshold) * near:
        return "borderline", f"{label} {value:g} is only just under the {threshold:g} filter"
    return "pass", ""


_LABELS = {
    "green": "\U0001F7E2 Green",
    "amber": "\U0001F7E1 Amber",
    "red": "\U0001F534 Red",
}

_DOTS = {
    "green": "\U0001F7E2",
    "amber": "\U0001F7E1",
    "red": "\U0001F534",
}


def _finalize(
    checks: list[tuple[str, str]],
    disqualifiers: list[str] | None = None,
    flags: list[str] | None = None,
    cap_green_at_amber: bool = False,
) -> dict:
    disqualifiers = disqualifiers or []
    flags = flags or []
    fails = [msg for status, msg in checks if status == "fail"]
    unknowns = [msg for status, msg in checks if status == "unknown"]
    borderline = [msg for status, msg in checks if status == "borderline"]

    if disqualifiers or fails:
        status = "red"
        reasons = disqualifiers + fails
    elif flags or borderline or unknowns:
        status = "amber"
        reasons = flags + borderline + unknowns
    else:
        status = "green"
        reasons = ["Clears every hard filter for this lens with current data"]

    if cap_green_at_amber and status == "green":
        status = "amber"
        reasons = ["Inherently speculative lens (MB PUNT) - capped at Amber even on a clean pass"]

    return {"status": status, "label": _LABELS[status], "dot": _DOTS[status], "reasons": reasons}


def _mb_scan(row: dict) -> dict:
    """A1 MB SCAN - Stage 1 hard filters + Stage 1B liquidity + auto-disqualifiers."""
    roce = _find(row, ("roce",))
    de = _find(row, ("debt", "equity"))
    pledge = _find(row, ("pledg",))
    promoter = _find(row, ("promoter", "hold"))
    sales5 = _find(row, ("sales", "growth", "5"))
    profit5 = _find(row, ("profit", "growth", "5"))
    opm = _find(row, ("opm",))
    mcap = _find(row, ("market", "cap"))
    pe = _find(row, ("price", "earning"), ("p/e",))

    checks = [
        _gt(roce, 20, "ROCE"),
        _lt(de, 0.5, "Debt/Equity"),
        _lt(pledge, 5, "Pledging %"),
        _gt(promoter, 40, "Promoter holding %"),
        _gt(sales5, 10, "5yr sales growth"),
        _gt(profit5, 10, "5yr profit growth"),
        _gt(opm, 15, "OPM"),
    ]
    disqualifiers = []
    if mcap is not None and mcap > 50_000:
        disqualifiers.append("Mcap > Rs 50,000 Cr - MB SCAN auto-disqualifier (too large)")
    if pe is not None and pe > 100:
        disqualifiers.append("P/E > 100 - MB SCAN auto-disqualifier")

    flags = []
    if pe is not None and pe < 1 and promoter is not None and promoter > 40:
        flags.append(
            "Stage 1B: P/E < 1 with high promoter holding - illiquidity red flag, "
            "check avg daily volume vs intended position size before trading"
        )

    return _finalize(checks, disqualifiers, flags)


def _quality_scan(row: dict) -> dict:
    """A2 Q SCAN - Part 1 business-quality hard filters + valuation stretch."""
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
        _gt(roce, 18, "ROCE"),
        _gt(roe, 15, "ROE"),
        _lt(de, 0.75, "Debt/Equity"),
        _lt(pledge, 10, "Pledging %"),
        _gt(sales5, 8, "5yr sales growth"),
        _gt(profit5, 8, "5yr profit growth"),
        _gt(opm, 12, "OPM"),
        _gt(interest_cov, 4, "Interest coverage"),
        _gt(promoter, 25, "Promoter holding %"),
    ]
    disqualifiers = []
    flags = []
    if pe is not None:
        if pe > 60:
            disqualifiers.append("P/E > 60 - valuation stretch well beyond Q SCAN's 45 ceiling")
        elif pe > 45:
            flags.append(f"P/E {pe:g} is above the Q SCAN 45 ceiling - check vs own 5yr median")

    return _finalize(checks, disqualifiers, flags)


def _punts(row: dict) -> dict:
    """A3 MB PUNT - kill-switch red flags only; always capped at Amber at best."""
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
        _gt(sales_growth, 40, "Quarterly sales growth"),
        _gt(profit_growth, 50, "Quarterly profit growth"),
    ]

    return _finalize(checks, disqualifiers, cap_green_at_amber=True)


def _deep_value(row: dict) -> dict:
    """A4 Deep Value Quality Screen - contrarian hard filters + falling-knife flag."""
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
        _gt(roce, 16, "ROCE"),
        _lt(de, 0.6, "Debt/Equity"),
        _gt(promoter, 45, "Promoter holding %"),
        _lt(pledge, 5, "Pledging %"),
        _gt(sales5, 10, "5yr sales growth"),
        _lt(pe, 18, "P/E"),
        _lt(pb, 3, "Price/Book"),
        _gt(profit5, 10, "5yr profit growth"),
        _gt(down_from_high, 25, "Down from 52w high"),
    ]
    flags = []
    if down_from_high is not None and down_from_high > 50:
        flags.append(
            f"Down {down_from_high:g}% from 52w high - verify this is contrarian value, "
            "not a falling knife (check the catalyst/thesis, not just the discount)"
        )

    return _finalize(checks, flags=flags)


_LENSES = {
    "mb_scan": _mb_scan,
    "quality_scan": _quality_scan,
    "punts": _punts,
    "deep_value": _deep_value,
}


def evaluate(key: str, row: dict) -> dict:
    """Deep-dive a single screen row for Fantastic Four lens `key`.

    Returns {"status": "green"|"amber"|"red", "label": "<emoji> Word", "reasons": [...]}.
    Unknown lenses get a neutral amber "not evaluated" verdict rather than
    raising, since this runs over live scraped data of uncertain shape.
    """
    lens = _LENSES.get(key)
    if lens is None:
        return {"status": "amber", "label": _LABELS["amber"], "dot": _DOTS["amber"], "reasons": ["No deep-dive rules defined for this lens"]}
    try:
        return lens(row)
    except Exception as e:  # scraped columns are never guaranteed - never break the table over it
        return {"status": "amber", "label": _LABELS["amber"], "dot": _DOTS["amber"], "reasons": [f"Deep-dive check errored: {e}"]}
