"""Thin async client for Screener.in - login, custom queries, and per-company lookups.

Ported from the screener-mcp project's server.py, stripped of MCP tool
decorators so it can be called directly from FastAPI request handlers.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup

SCREENER_API_BASE = "https://www.screener.in"

HEADERS = {
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "accept-language": "en-GB,en-US;q=0.9,en;q=0.8",
    "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36",
}

# Module-level session state, populated by login_with_credentials().
cookies: dict[str, str] = {"theme": "auto"}

# Every outbound request - screen queries AND per-company page fetches -
# goes through _get(), so throttling it here is a single choke point for
# the whole app. Without this, a screen refresh (up to 5 pages) plus its
# per-stock company-page enrichment (one request per result row) fired
# dozens of concurrent requests at once, which got Screener.in to 429 and
# then briefly hard-block the connection entirely (a confirmed real
# incident, not theoretical).
#
# Was loosened to Semaphore(5)/0.15s on 2026-07-18 per explicit user
# request; reverted back to these conservative values after every tab
# started failing with ConnectError ("All connection attempts failed") -
# a network-level block, not just a 429 - shortly after the loosened
# throttle went live. Don't loosen this again without confirming via the
# curl/browser diagnostic (see chat history) that it's actually safe.
_REQUEST_SEMAPHORE = asyncio.Semaphore(2)
_MIN_REQUEST_INTERVAL_SECONDS = 0.6
_last_request_at = 0.0
_throttle_lock = asyncio.Lock()


async def _throttle() -> None:
    global _last_request_at
    async with _throttle_lock:
        wait = _last_request_at + _MIN_REQUEST_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            await asyncio.sleep(wait)
        _last_request_at = time.monotonic()


def _extract_login_error(html: str) -> str:
    """Pull the actual reason out of a re-rendered login page - Django form
    errors, a captcha challenge, etc - instead of guessing blind."""
    soup = BeautifulSoup(html, "html.parser")
    errors = [_clean(li.get_text()) for li in soup.find_all("li", class_="errorlist") or soup.select(".errorlist li")]
    if not errors:
        error_div = soup.find(class_=re.compile("error", re.I))
        if error_div:
            errors = [_clean(error_div.get_text())]
    if soup.find(attrs={"class": re.compile("captcha|recaptcha", re.I)}) or "captcha" in html.lower():
        errors.append("page appears to require a captcha - credential-based scripted login may no longer work")
    return "; ".join(e for e in errors if e)


async def login_with_credentials(username: str, password: str) -> None:
    """Log into Screener.in and populate the module-level cookie jar."""
    async with httpx.AsyncClient() as client:
        login_page = await client.get(f"{SCREENER_API_BASE}/login/", headers=HEADERS)
        csrftoken = login_page.cookies.get("csrftoken")
        if not csrftoken:
            raise RuntimeError("Could not load Screener.in login page (no csrftoken cookie)")

        response = await client.post(
            f"{SCREENER_API_BASE}/login/",
            headers={**HEADERS, "referer": f"{SCREENER_API_BASE}/login/"},
            cookies={"csrftoken": csrftoken},
            data={
                "csrfmiddlewaretoken": csrftoken,
                "username": username,
                "password": password,
                "next": "",
            },
        )
        # A successful login redirects (302) to /dash/; a failed login
        # re-renders the login page (200). The sessionid cookie is the
        # real success signal either way.
        sessionid = response.cookies.get("sessionid") or client.cookies.get("sessionid")
        if not sessionid:
            error_text = _extract_login_error(response.text)
            raise RuntimeError(
                f"Screener.in login failed (HTTP {response.status_code}) - "
                f"{error_text or 'check SCREENER_USERNAME/SCREENER_PASSWORD'}"
            )

        cookies["csrftoken"] = response.cookies.get("csrftoken", csrftoken)
        cookies["sessionid"] = sessionid
        logging.info("Logged into Screener.in as %s", username)


def is_logged_in() -> bool:
    return bool(cookies.get("sessionid"))


async def _get(endpoint: str, params: dict[str, Any] | None = None, _retries: int = 4) -> httpx.Response:
    async with _REQUEST_SEMAPHORE:
        await _throttle()
        async with httpx.AsyncClient() as client:
            response = await client.get(
                f"{SCREENER_API_BASE}/{endpoint}", headers=HEADERS, cookies=cookies, params=params
            )

    if response.status_code == 429 and _retries > 0:
        # 3s, 6s, 9s, 12s (30s total worst case) - a full background prefetch
        # pass over every lens plus a manual tab click can legitimately queue
        # up enough requests to trip Screener.in's rate limit even under the
        # throttle above; that's a transient window, not a real block, so
        # give it room to clear instead of surfacing a 429 to the user.
        backoff = 3.0 * (5 - _retries)
        logging.warning("Screener.in rate-limited %s - backing off %.0fs (%d retries left)", endpoint, backoff, _retries)
        await asyncio.sleep(backoff)
        return await _get(endpoint, params=params, _retries=_retries - 1)

    # Don't raise on unfollowed redirects (e.g. an expired/missing
    # session sends screen/raw/ to /register/ with a 302) - let callers
    # parse whatever page actually came back instead of hard-failing.
    if response.status_code >= 400:
        response.raise_for_status()
    return response


async def get_warehouse_and_company_id(symbol: str) -> tuple[str, str, str]:
    """Resolve `symbol` - a full company name ("Infosys") or an NSE/BSE
    code ("INFY") work identically, same as typing into Screener.in's own
    search box - to (warehouse_id, company_id, resolved_symbol). Callers
    must use the resolved symbol for any further page fetch, not the raw
    input: Screener's URLs are keyed by its canonical code, not by name."""
    api = f"{SCREENER_API_BASE}/api/company/search/"
    async with httpx.AsyncClient() as client:
        # params= so names containing "&" or spaces (e.g. "M&M") are encoded
        # rather than splitting the query string.
        search = await client.get(api, params={"q": symbol})
        results = json.loads(search.content)
        if not results:
            raise ValueError(f"No company found for: {symbol}")
        company_url = results[0]["url"]
        parts = [p for p in company_url.strip("/").split("/") if p]
        if len(parts) < 2 or parts[0] != "company":
            raise ValueError(f"Could not resolve a company page for: {symbol}")
        resolved_symbol = parts[1]
        html = await client.get(SCREENER_API_BASE + company_url)
        warehouse_id = re.findall(r"formaction=./user/company/export/(.*?)/.", html.text)
        company_id = re.findall(r"formaction=./api/company/(.*?)/add/.", html.text)
        if not warehouse_id or not company_id:
            raise ValueError(f"Could not resolve company id for: {symbol}")
        return warehouse_id[0], company_id[0], resolved_symbol


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_screen_table(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="data-table")
    if not table:
        return {"summary": "No matching stocks found", "stocks": []}

    # Screener's screen-results table has no <thead> - the header row is
    # just the first <tr> inside <tbody>, using <th> instead of <td>.
    header_row = table.find("thead")
    header_cells = header_row.find_all("th") if header_row else table.find("tr").find_all("th")
    headers: list[str] = []
    seen: dict[str, int] = {}
    for th in header_cells:
        text = _clean(th.get_text())
        seen[text] = seen.get(text, 0) + 1
        headers.append(text if seen[text] == 1 else f"{text}_{seen[text]}")

    body = table.find("tbody") or table
    stocks = []
    for tr in body.find_all("tr"):
        cells = tr.find_all("td")
        if not cells or len(cells) != len(headers):
            continue
        row: dict[str, Any] = {}
        for header, cell in zip(headers, cells):
            a_tag = cell.find("a")
            if a_tag and a_tag.get("href", "").startswith("/company/"):
                row[header] = a_tag.get_text(strip=True)
                href = a_tag["href"]
                row["_url"] = SCREENER_API_BASE + href
                parts = [p for p in href.strip("/").split("/") if p]
                if len(parts) > 1 and parts[0] == "company":
                    row["_symbol"] = parts[1]
            else:
                row[header] = _clean(cell.get_text())
        stocks.append(row)

    summary_tag = soup.find(attrs={"data-page-info": True})
    summary = _clean(summary_tag.get_text()) if summary_tag else f"Found {len(stocks)} matches"
    return {"summary": summary, "stocks": stocks}


async def screen_stocks(query: str, sort: str = "", order: str = "desc", page: int | None = None) -> dict[str, Any]:
    params = {"query": query, "sort": sort, "order": order}
    if page:
        params["page"] = str(page)
    response = await _get("screen/raw/", params=params)
    return _parse_screen_table(response.text)


async def screen_stocks_all_pages(query: str, sort: str = "", order: str = "desc", max_pages: int = 5) -> dict[str, Any]:
    """Page through a screen query until results stop growing or max_pages is hit."""
    all_stocks: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()
    summary = ""
    for page in range(1, max_pages + 1):
        result = await screen_stocks(query, sort=sort, order=order, page=page)
        summary = result["summary"]
        new_rows = [s for s in result["stocks"] if s.get("_symbol") not in seen_symbols]
        if not new_rows:
            break
        for row in new_rows:
            seen_symbols.add(row.get("_symbol"))
        all_stocks.extend(new_rows)
    return {"summary": summary, "stocks": all_stocks}


async def get_screens_page(page: int | None = None) -> list[dict[str, str]]:
    endpoint = f"screens/?page={page}" if page else "screens/"
    response = await _get(endpoint)
    soup = BeautifulSoup(response.text, "html.parser")
    header_content = soup.find("div", class_="flex-row flex-space-between")
    if not header_content:
        return []
    body_content = header_content.find_next("ul").find_all("li")
    return [
        {"text": li.get_text(strip=True), "href": SCREENER_API_BASE + li.a["href"]}
        for li in body_content
        if li.a
    ]


# Per-symbol cache: the same stock's company page was being re-scraped
# from scratch every time it appeared in ANY lens's results - including
# duplicate fetches for the same stock across different lenses within a
# single Strong Picks pull. This data (D/E, promoter %, 5yr growth, etc)
# is annual/quarterly-cadence and doesn't meaningfully change intra-day,
# so a 24h TTL eliminates nearly all of that duplicate work while staying
# far shorter-lived than the 7-day cache qualitative_engine.py uses for
# fuzzier qualitative facts.
_RATIOS_CACHE: dict[str, tuple[float, dict]] = {}
_RATIOS_CACHE_TTL_SECONDS = 24 * 60 * 60


async def get_full_ratios(symbol: str) -> dict[str, str]:
    cached = _RATIOS_CACHE.get(symbol)
    if cached and time.time() - cached[0] < _RATIOS_CACHE_TTL_SECONDS:
        return cached[1]
    ratios = await _get_full_ratios_uncached(symbol)
    _RATIOS_CACHE[symbol] = (time.time(), ratios)
    return ratios


async def _get_full_ratios_uncached(symbol: str) -> dict[str, str]:
    """Extra per-stock fields a screen's raw/preview table never includes -
    it only ever returns a fixed default column set (S.No, Name, CMP, P/E,
    Mar Cap, Div Yld, NP Qtr, Qtr Profit Var, Sales Qtr, Qtr Sales Var,
    ROCE, ROE 3Yr, 1Yr return, Down, 3Yrs return, Sales Var 3Yrs, Profit
    Var 3Yrs, 200 DMA, Free Cash Flow, FCF Prev Ann) regardless of what's in
    the query. So Debt/Equity, Promoter holding %, Pledging %, and 5yr
    sales/profit growth - needed for the RAG deep-dive's Layer 1 hard
    filters - have to come from the company page itself instead. Debt/
    Equity specifically isn't a displayed ratio at all for most companies;
    it's computed here from the Balance Sheet section (Borrowings /
    (Equity Capital + Reserves)) - skipped for balance sheets that don't
    have a plain "Borrowings" row (banks/NBFCs report differently) rather
    than forcing a formula that wouldn't apply to them.

    Best-effort: Screener's page structure isn't guaranteed stable and this
    isn't covered by an integration test against live data (this
    environment can't reach screener.in) - a section that can't be found
    is simply omitted, never guessed. Callers already treat a missing
    field as Unknown, not a failure, so a partial result here is safe.
    """
    ratios: dict[str, str] = {}
    try:
        response = await _get(f"company/{symbol}/consolidated/")
    except Exception:
        return ratios
    soup = BeautifulSoup(response.text, "html.parser")

    # Top-ratios widget - same one get_quick_ratios uses, gives an annual
    # (not 3yr-averaged) ROCE/ROE reading plus whatever else Screener
    # surfaces there for this company (varies - e.g. "Debt" shows up here
    # for some debt-heavy sectors).
    top_ratios_ul = soup.find("ul", id="top-ratios")
    if top_ratios_ul:
        for li in top_ratios_ul.find_all("li"):
            name_el = li.find("span", class_="name")
            value_el = li.find("span", class_="number")
            if name_el and value_el:
                ratios[_clean(name_el.get_text())] = _clean(value_el.get_text())

    # "Compounded Sales Growth" / "Compounded Profit Growth" boxes: each is
    # a small table preceded by a heading with that text, with rows like
    # "5 Years:" / value.
    for heading_text, out_key in (
        ("compounded sales growth", "Sales growth 5Years"),
        ("compounded profit growth", "Profit growth 5Years"),
    ):
        try:
            heading = soup.find(
                lambda tag: tag.name in ("h3", "h4", "th")
                and heading_text in _clean(tag.get_text()).lower()
            )
            table = heading.find_next("table") if heading else None
            if not table:
                continue
            for tr in table.find_all("tr"):
                cells = tr.find_all("td")
                if len(cells) == 2 and "5 years" in _clean(cells[0].get_text()).lower():
                    ratios[out_key] = _clean(cells[1].get_text())
                    break
        except Exception:
            continue

    # Debt/Equity: not a top-ratio for most companies, so compute it from
    # the Balance Sheet section (Borrowings / (Equity Capital + Reserves),
    # latest annual column) - the standard definition, and the same source
    # Screener's own site uses. Skipped (left Unknown, never guessed) for
    # balance sheets that don't have a plain "Borrowings" row - banks/NBFCs
    # report structurally differently (deposits, not borrowings) and
    # forcing this formula on them would be wrong, not just imprecise.
    try:
        bs_section = soup.find(id="balance-sheet")
        bs_table = bs_section.find("table") if bs_section else None
        if bs_table:

            def _row_last_value(label_keyword: str) -> str | None:
                for tr in bs_table.find_all("tr"):
                    cells = tr.find_all(["td", "th"])
                    if len(cells) < 2:
                        continue
                    label = _clean(cells[0].get_text()).lower()
                    if label_keyword in label:
                        return _clean(cells[-1].get_text())
                return None

            borrowings = _row_last_value("borrowings")
            equity_capital = _row_last_value("equity capital")
            reserves = _row_last_value("reserves")
            if borrowings is not None and equity_capital is not None and reserves is not None:
                try:
                    borrowings_n = float(borrowings.replace(",", "").strip() or 0)
                    equity_n = float(equity_capital.replace(",", "").strip() or 0) + float(
                        reserves.replace(",", "").strip() or 0
                    )
                    if equity_n > 0:
                        ratios["Debt to equity"] = f"{borrowings_n / equity_n:.2f}"
                except ValueError:
                    pass
    except Exception:
        pass

    # Shareholding pattern: latest-quarter Promoters row, plus its preceding
    # quarter (to compute the change), and pledging. Screener.in only
    # renders an explicit "Pledged" line when pledging is genuinely
    # non-zero - for a clean stock there's nothing to scrape, which used to
    # look identical to a scrape failure and forced every result to Amber.
    # The fix: absence of a "Pledg" mention while the Promoter row itself
    # rendered fine means 0%, not Unknown. Absence of the whole
    # shareholding section (promoter_row_found stays False) is the real
    # failure signal and is left alone.
    try:
        shp_section = soup.find(id=re.compile("quarterly-shp|shareholding", re.I))
        promoter_row_found = False
        if shp_section:
            for tr in shp_section.find_all("tr"):
                cells = tr.find_all("td")
                if len(cells) < 2 or "promoter" not in _clean(cells[0].get_text()).lower():
                    continue
                promoter_row_found = True
                values = [_clean(c.get_text()) for c in cells[1:]]
                if values:
                    ratios["Promoter holding"] = values[-1]
                if len(values) >= 2:
                    try:
                        latest_n = float(values[-1].replace("%", "").strip())
                        prev_n = float(values[-2].replace("%", "").strip())
                        ratios["Change in promoter holding"] = f"{latest_n - prev_n:.2f}"
                    except ValueError:
                        pass
                break
            if promoter_row_found:
                pledge_text = shp_section.find(string=re.compile("pledg", re.I))
                if pledge_text:
                    match = re.search(r"[\d.]+", str(pledge_text))
                    if match:
                        ratios["Pledged percentage"] = match.group()
                else:
                    ratios.setdefault("Pledged percentage", "0.00")
    except Exception:
        pass

    return ratios


async def get_quick_ratios(symbol: str) -> dict[str, Any]:
    """Company-page 'top ratios' widget: Market Cap, P/E, ROCE, ROE, etc.
    `symbol` can be a full company name or an NSE/BSE code - resolved via
    Screener.in's own search, same as its site search box accepts both."""
    warehouse_id, company_id, resolved_symbol = await get_warehouse_and_company_id(symbol)
    response = await _get(f"company/{resolved_symbol}/consolidated/")
    soup = BeautifulSoup(response.text, "html.parser")
    ratios: dict[str, str] = {}
    ul = soup.find("ul", id="top-ratios")
    if ul:
        for li in ul.find_all("li"):
            name_el = li.find("span", class_="name")
            value_el = li.find("span", class_="number")
            if name_el and value_el:
                ratios[_clean(name_el.get_text())] = _clean(value_el.get_text())
    name_el = soup.find("h1")
    return {
        "symbol": resolved_symbol,
        "company_id": company_id,
        "name": _clean(name_el.get_text()) if name_el else resolved_symbol,
        "ratios": ratios,
        "url": f"{SCREENER_API_BASE}/company/{resolved_symbol}/consolidated/",
    }
