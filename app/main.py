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
from app.fantastic_four import FANTASTIC_FOUR

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")

SCREENER_USERNAME = os.getenv("SCREENER_USERNAME")
SCREENER_PASSWORD = os.getenv("SCREENER_PASSWORD")

app = FastAPI(title="StocksIQ")

# Simple in-memory cache so repeated tab clicks don't re-scrape Screener.in
# every time. TTL keeps results fresh enough for a daily-use screening tool.
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_TTL_SECONDS = 60 * 60  # 1 hour


async def _cached(key: str, fetch):
    now = time.time()
    cached = _CACHE.get(key)
    if cached and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]
    value = await fetch()
    _CACHE[key] = (now, value)
    return value


@app.on_event("startup")
async def startup():
    if SCREENER_USERNAME and SCREENER_PASSWORD:
        try:
            await sc.login_with_credentials(SCREENER_USERNAME, SCREENER_PASSWORD)
        except Exception:
            logging.exception("Screener.in login failed at startup - will retry lazily on first request")
    else:
        logging.warning("SCREENER_USERNAME/SCREENER_PASSWORD not set - running unauthenticated")


async def _ensure_login():
    if not sc.is_logged_in() and SCREENER_USERNAME and SCREENER_PASSWORD:
        await sc.login_with_credentials(SCREENER_USERNAME, SCREENER_PASSWORD)


@app.get("/api/health")
async def health():
    return {"status": "ok", "logged_in": sc.is_logged_in()}


@app.get("/api/fantastic-four")
async def fantastic_four_list():
    return {
        key: {"label": v["label"], "description": v["description"]}
        for key, v in FANTASTIC_FOUR.items()
    }


def _attach_rag(key: str, stock: dict) -> dict:
    """Deep-dive one row against its lens's framework rules (see rag_engine.py)
    and surface the verdict as the row's first column, RAG-style."""
    verdict = rag_engine.evaluate(key, stock)
    row = {"RAG": verdict["label"], **stock}
    row["_rag_reasons"] = " | ".join(verdict["reasons"])
    return row


async def _get_screen_results(key: str, refresh: bool = False) -> dict:
    """{summary, stocks} for a Fantastic Four screen, cached under one key
    shared by every caller so results (and their shape) stay consistent.
    Each stock row carries a deep-dived RAG verdict for this lens."""
    if refresh:
        _CACHE.pop(f"ff:{key}", None)
    screen = FANTASTIC_FOUR[key]

    async def fetch():
        result = await sc.screen_stocks_all_pages(screen["query"])
        result["stocks"] = [_attach_rag(key, stock) for stock in result["stocks"]]
        return result

    return await _cached(f"ff:{key}", fetch)


@app.get("/api/fantastic-four/{key}")
async def fantastic_four_results(key: str, refresh: bool = False):
    if key not in FANTASTIC_FOUR:
        raise HTTPException(404, f"Unknown screen: {key}")
    await _ensure_login()
    screen = FANTASTIC_FOUR[key]
    result = await _get_screen_results(key, refresh=refresh)
    return {"label": screen["label"], "description": screen["description"], **result}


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
    each of Vikrant's Fantastic Four (membership in that screen's live
    result set - not a re-implementation of the filter math)."""
    await _ensure_login()
    symbol = symbol.strip().upper()

    try:
        quick_ratios = await sc.get_quick_ratios(symbol)
    except Exception as e:
        raise HTTPException(404, f"Could not find stock '{symbol}': {e}")

    async def check(key: str):
        result = await _get_screen_results(key)
        passed = any(s.get("_symbol") == symbol for s in result["stocks"])
        return key, passed

    checks = await asyncio.gather(*(check(key) for key in FANTASTIC_FOUR))
    verdicts = {
        key: {"label": FANTASTIC_FOUR[key]["label"], "passes_hard_filters": passed}
        for key, passed in checks
    }

    return {
        **quick_ratios,
        "fantastic_four_verdicts": verdicts,
        "note": (
            "Quantitative pre-screen only - hard-filter pass/fail against each "
            "screen's live Screener.in results. Qualitative checks (moat, annual "
            "report, concall highlights) still need a full manual/Claude deep-dive."
        ),
    }


static_dir = Path(__file__).parent / "static"
app.mount("/", StaticFiles(directory=static_dir, html=True), name="static")
