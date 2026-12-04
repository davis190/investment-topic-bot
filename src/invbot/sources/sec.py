"""SEC EDGAR reference data. Fair access: ≤10 req/s with a declared User-Agent (see secrets.edgar_user_agent)."""

from __future__ import annotations

from invbot.sources.http import sec_client
from invbot.storage import Storage, age_hours, read_json, write_json

TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
TICKERS_KEY = "ref/sec_company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"


def refresh_ticker_map(store: Storage) -> dict[str, dict]:
    resp = sec_client().get(TICKERS_URL)
    resp.raise_for_status()
    out = {}
    for row in resp.json().values():
        t = str(row["ticker"]).upper()
        out.setdefault(t, {"ticker": t, "cik": f"{int(row['cik_str']):010d}", "name": row["title"]})
    write_json(store, TICKERS_KEY, out)
    return out


def ticker_map(store: Storage, max_age_hours: float = 24) -> dict[str, dict]:
    age = age_hours(store, TICKERS_KEY)
    if age is not None and age < max_age_hours:
        return read_json(store, TICKERS_KEY) or {}
    try:
        return refresh_ticker_map(store)
    except Exception:
        cached = read_json(store, TICKERS_KEY)
        if cached:
            return cached
        raise


def lookup(tmap: dict[str, dict], ticker: str) -> dict | None:
    t = ticker.upper().lstrip("$")
    return tmap.get(t) or tmap.get(t.replace(".", "-")) or tmap.get(t.replace("-", "."))
