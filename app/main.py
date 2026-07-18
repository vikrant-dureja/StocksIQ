from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

from app import rag_engine
from app import screener_client as sc
from app.super_heroes import SUPER_HEROES

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

SCREENER_USERNAME = os.getenv("SCREENER_USERNAME")
SCREENER_PASSWORD = os.getenv("SCREENER_PASSWORD")

app = FastAPI(title="StocksIQ")

# Simple in-memory cache so repeated tab clicks don't re-scrape Screener.in
# every time. TTL keeps results fresh enough for a daily-use screening tool.
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 60 * 60  # 1 hour

# If two requests for the same key land before either has a cached result
# (e.g. the browser loads a screen tab directly while Strong Picks is also
# pulling every screen), share the one in-flight fetch instead of firing a
# duplicate full pull - this was doubling (or worse) the request volume
# against Screener.in and contributed to a real 429/connection-block
# incident.
_INFLIGHT: dict[str, asyncio.Task] = {}


async def _cached(key: str, fetch):
    now = time.time()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]
    if key in _INFLIGHT:
        return await _INFLIGHT[key]
    task = asyncio.ensure_future(fetch())
    _INFLIGHT[key] = task
    try:
        value = await task
    finally:
        _INFLIGHT.pop(key, None)
    _CACHE[key] = (time.time(), value)
    return value


@app.on_event("startup")
async def startup():
    if SCREENER_USERNAME and SCREENER_PASSWORD:

        async def _login():
            try:
                await sc.login_with_credentials(SCREENER_USERNAME, SCREENER_PASSWORD)
            except Exception:
                logging.exception("Screener.in login failed at startup - will retry lazily on first request")

        # Fire-and-forget rather than awaited: two sequential HTTP round-trips
        # to Screener.in shouldn't block FastAPI from accepting traffic (e.g.
        # /api/health) on cold start. _ensure_login() below is the safety net
        # if the first real request arrives before this finishes.
        asyncio.create_task(_login())
    else:
        logging.warning("SCREENER_USERNAME/SCREENER_PASSWORD not set - running unauthenticated")


async def _ensure_login():
    if not sc.is_logged_in() and SCREENER_USERNAME and SCREENER_PASSWORD:
        await sc.login_with_credentials(SCREENER_USERNAME, SCREENER_PASSWORD)


@app.get("/api/health")
async def health():
    return {"status": "ok", "logged_in": sc.is_logged_in()}


@app.get("/api/super-heroes")
async def super_heroes_list():
    return {
        key: {"label": v["label"], "description": v["description"]}
        for key, v in SUPER_HEROES.items()
    }


# Caps concurrent company-page fetches (for Debt/Equity, Promoter holding,
# 5yr growth etc - fields a screen's raw table never returns, see
# screener_client.get_full_ratios). screener_client._get() already
# throttles every request globally, so this is a secondary, smaller cap.
# Was bumped 3->5 alongside the global throttle's loosening, reverted back
# to 3 when that loosening was reverted (see screener_client.py).
_RATIOS_SEMAPHORE = asyncio.Semaphore(3)


async def _fetch_extra_ratios(symbol: str | None) -> dict:
    if not symbol:
        return {}
    async with _RATIOS_SEMAPHORE:
        try:
            return await sc.get_full_ratios(symbol)
        except Exception:
            logging.warning("Could not fetch extra ratios for %s", symbol, exc_info=True)
            return {}


async def _attach_rag(key: str, stock: dict) -> dict:
    """Deep-dive one row against its lens's framework rules (see rag_engine.py)
    and surface the verdict as the row's first column, RAG-style. Enriches
    the row with company-page-only fields first (Debt/Equity, Promoter
    holding %, 5yr growth - never present in a screen's raw table, see
    screener_client.get_full_ratios), then evaluates. Async throughout
    because both that fetch and an optional Layer 2B qualitative API call
    (see app/qualitative_engine.py) are I/O."""
    extra = await _fetch_extra_ratios(stock.get("_symbol"))
    full_row = {**stock, **extra}
    verdict = await rag_engine.evaluate(key, full_row)
    row = {"RAG": verdict["dot"], **full_row}
    row["_rag_status"] = verdict["status"]
    row["_rag_reasons"] = f"{verdict['label']} - " + " | ".join(verdict["reasons"])
    row["_needs_qual_review"] = verdict.get("needs_review", False)
    return row


async def _get_screen_results(key: str, refresh: bool = False) -> dict:
    """{summary, stocks} for a Super Heroes screen, cached under one key
    shared by every caller so results (and their shape) stay consistent.
    Each stock row carries a deep-dived RAG verdict for this lens."""
    if refresh:
        _CACHE.pop(f"sh:{key}", None)
    screen = SUPER_HEROES[key]

    async def fetch():
        result = await sc.screen_stocks_all_pages(screen["query"])
        result["stocks"] = await asyncio.gather(*(_attach_rag(key, stock) for stock in result["stocks"]))
        return result

    return await _cached(f"sh:{key}", fetch)


STRONG_PICKS_KEY = "strong_picks"


async def _strong_picks_results(refresh: bool = False) -> dict:
    """Stocks that are Green in one or more Super Heroes screens, each
    tagged with which screen(s) it came from. Not its own screener query -
    just an aggregation over the others' already-deep-dived results."""
    all_results = await asyncio.gather(
        *(_get_screen_results(key, refresh=refresh) for key in SUPER_HEROES)
    )
    picks: dict[str, dict] = {}
    for key, result in zip(SUPER_HEROES, all_results):
        label = SUPER_HEROES[key]["label"]
        for stock in result["stocks"]:
            if stock.get("_rag_status") != "green":
                continue
            symbol = stock.get("_symbol") or stock.get("Name")
            if symbol in picks:
                picks[symbol]["Source"] += f", {label}"
            else:
                row = dict(stock)
                row["Source"] = label
                picks[symbol] = row
    stocks = list(picks.values())
    return {"summary": f"{len(stocks)} stock(s) Green across Vikrant's Super Heroes", "stocks": stocks}


@app.get("/api/super-heroes/{key}")
async def super_heroes_results(key: str, refresh: bool = False):
    if key != STRONG_PICKS_KEY and key not in SUPER_HEROES:
        raise HTTPException(404, f"Unknown screen: {key}")
    await _ensure_login()
    try:
        if key == STRONG_PICKS_KEY:
            result = await _strong_picks_results(refresh=refresh)
            return {
                "label": "Strong Picks",
                "description": "Stocks currently Green across one or more of Vikrant's Super Heroes screens.",
                **result,
            }
        screen = SUPER_HEROES[key]
        result = await _get_screen_results(key, refresh=refresh)
        return {"label": screen["label"], "description": screen["description"], **result}
    except Exception as e:
        logging.warning("Fetching %s failed", key, exc_info=True)
        raise HTTPException(
            502, f"Screener.in didn't respond (rate-limited or temporarily unreachable) - try again shortly: {e}"
        )


@app.get("/api/community-screens")
async def community_screens(page: Optional[int] = None, refresh: bool = False):
    await _ensure_login()

    async def fetch():
        return {"screens": await sc.get_screens_page(page)}

    key = f"community:{page or 1}"
    if refresh:
        _CACHE.pop(key, None)
    return await _cached(key, fetch)


@app.get("/api/screen")
async def custom_screen(query: str, sort: str = "", order: str = "desc", page: Optional[int] = None):
    await _ensure_login()
    try:
        return await sc.screen_stocks(query, sort=sort, order=order, page=page)
    except Exception as e:
        raise HTTPException(400, f"Error running query: {e}")


@app.get("/api/stock/{symbol}")
async def stock_lookup(symbol: str):
    """Quick ratios for a stock, plus a quantitative pre-screen against
    each of Vikrant's Super Heroes (membership in that screen's live
    result set - not a re-implementation of the filter math). `symbol`
    can be a full company name ("Infosys") or an NSE/BSE code ("INFY") -
    both resolve via Screener.in's own search, same as its site search."""
    await _ensure_login()
    symbol = symbol.strip()

    try:
        quick_ratios = await sc.get_quick_ratios(symbol)
    except Exception as e:
        raise HTTPException(404, f"Could not find stock '{symbol}': {e}")

    resolved_symbol = quick_ratios["symbol"]

    async def check(key: str):
        result = await _get_screen_results(key)
        passed = any(s.get("_symbol") == resolved_symbol for s in result["stocks"])
        return key, passed

    checks = await asyncio.gather(*(check(key) for key in SUPER_HEROES))
    verdicts = {
        key: {"label": SUPER_HEROES[key]["label"], "passes_hard_filters": passed}
        for key, passed in checks
    }

    return {
        **quick_ratios,
        "super_heroes_verdicts": verdicts,
        "note": (
            "Quantitative pre-screen only - hard-filter pass/fail against each "
            "screen's live Screener.in results. Qualitative checks (moat, annual "
            "report, concall highlights) still need a full manual/Claude deep-dive."
        ),
    }


static_dir = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
