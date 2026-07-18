"""Layer 2B qualitative resolver — optional, opt-in (Gap 4 of the v2 spec).

Q1 (margin trend), Q2 (PAT-growth source), Q3 (moat), Q6 (notes-to-accounts)
and Q8 (concentration) need an actual annual-report/MD&A/concall read that
no numeric Screener.in field can provide. Left unresolved, a stock can reach
Green on Layer 1 + Layer 3 alone with zero qualitative verification - which
is exactly how a case like One Global Services (merger-artifact ROCE, later
caught only by Q1/Q3/Q6 in a manual scan) could pass here undetected.

This module fills those five in with one Claude API call per stock, using
Claude's server-side web-search tool - but ONLY for stocks that already
cleared Layer 1 (see rag_engine._finalize_scan), to keep the cost bounded to
real candidates rather than every row in a screen.

Fully inert unless BOTH of these are set:
  - ANTHROPIC_API_KEY   (your own key - this makes real, billed API calls)
  - ENABLE_QUALITATIVE_REVIEW=true

Without both, rag_engine.py falls back to reporting these five checks
Unknown, same as before this module existed - nothing breaks if you don't
opt in. Results are cached in-memory per symbol for 7 days, since moat/
concentration/governance facts don't change day to day.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
ENABLE_QUALITATIVE_REVIEW = os.getenv("ENABLE_QUALITATIVE_REVIEW", "").strip().lower() == "true"
_MODEL = os.getenv("QUALITATIVE_REVIEW_MODEL", "claude-sonnet-5")

_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days - qualitative facts don't change daily

# Caps concurrent web-search-backed API calls so a screen with many Layer-1
# passes doesn't fire dozens of simultaneous requests at once.
_SEMAPHORE = asyncio.Semaphore(3)

_PROMPT_TEMPLATE = """Research {name} ({symbol}), an Indian-listed company, using web search. \
Answer each question concisely as Pass/Partial/Fail/Unknown with a one-line reason, based on \
recent (last 1-2 year) filings, annual reports, concall commentary, and news coverage.

Q1. Is recent margin expansion structural (pricing power, mix shift, scale) or cyclical \
(competitor distress, commodity tailwind, one-off)? Pass if structural/stable, Fail if clearly \
cyclical-driven.
Q2. Is profit growth driven mainly by revenue growth or margin expansion (durable) vs falling \
interest cost or one-off other income (a mirage)? Pass if (a) or (b), Fail if (c) dominant.
Q3. Name a specific, defensible competitive moat (pricing power/brand/switching cost/regulatory \
barrier/network effect/genuine scale) if one exists. Pass if nameable and defensible, Partial if \
scale-only, Fail if none.
Q6. Check recent Notes to Accounts / annual report / news for contingent liabilities, \
guarantees, or related-party transaction red flags. Pass if clean, Fail if a real item found.
Q8. Is revenue concentrated in a single customer (>25%) or segment (>80%) or geography? Pass if \
diversified, Partial if one concentration factor, Fail if multiple stack together.

Also flag any governance red flags: promoter pledging changes, SEBI actions, auditor \
qualifications, or NCLT/merger history that artificially inflates numbers (e.g. a merger \
creating a one-off ROCE spike). Set governance_flag to a short description if found, else null.

Respond with ONLY a JSON object, no other text, in exactly this shape:
{{"q1": {{"status": "Pass|Partial|Fail|Unknown", "reason": "..."}}, \
"q2": {{"status": "...", "reason": "..."}}, \
"q3": {{"status": "...", "reason": "..."}}, \
"q6": {{"status": "...", "reason": "..."}}, \
"q8": {{"status": "...", "reason": "..."}}, \
"governance_flag": "short description" or null}}"""


def is_enabled() -> bool:
    return bool(ANTHROPIC_API_KEY) and ENABLE_QUALITATIVE_REVIEW


async def resolve(symbol: str, name: str) -> dict | None:
    """Returns the parsed qualitative dict, or None if disabled/unavailable.
    Never raises - a failed or malformed LLM call degrades to Unknown for
    those five checks, exactly as if this module didn't exist."""
    if not is_enabled():
        return None

    cache_key = symbol or name
    if not cache_key:
        return None
    cached = _CACHE.get(cache_key)
    if cached and time.time() - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    async with _SEMAPHORE:
        try:
            import anthropic  # imported lazily - stays an optional dependency until opted in

            client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
            response = await client.messages.create(
                model=_MODEL,
                max_tokens=1024,
                tools=[{"type": "web_search_20250305", "name": "web_search"}],
                messages=[{"role": "user", "content": _PROMPT_TEMPLATE.format(name=name, symbol=symbol)}],
            )
            text = "".join(block.text for block in response.content if getattr(block, "type", None) == "text")
            start, end = text.find("{"), text.rfind("}")
            if start == -1 or end == -1:
                logging.warning("Qualitative Layer 2B resolution for %s returned no JSON", symbol)
                return None
            parsed = json.loads(text[start : end + 1])
        except Exception:
            logging.exception("Qualitative Layer 2B resolution failed for %s", symbol)
            return None

    _CACHE[cache_key] = (time.time(), parsed)
    return parsed
