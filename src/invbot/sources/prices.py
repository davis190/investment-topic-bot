"""Prices: Yahoo daily bars (stats) + Finnhub quote (intraday). Numbers here are the only numbers agents quote."""

from __future__ import annotations

from datetime import UTC, datetime

from invbot.sources.http import client
from invbot.storage import Storage, read_json, write_json


def yahoo_daily(ticker: str) -> list[tuple[str, float]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1y&interval=1d"
    resp = client().get(url)
    resp.raise_for_status()
    res = resp.json()["chart"]["result"][0]
    closes = res["indicators"]["quote"][0]["close"]
    return [(datetime.fromtimestamp(t, UTC).date().isoformat(), c)
            for t, c in zip(res["timestamp"], closes, strict=False) if c is not None]


def finnhub_quote(ticker: str) -> dict:
    from invbot.secrets import finnhub_key

    resp = client().get(f"https://finnhub.io/api/v1/quote?symbol={ticker}&token={finnhub_key()}")
    resp.raise_for_status()
    q = resp.json()
    if not q.get("c"):
        raise ValueError(f"no quote for {ticker}")
    return {"price": q["c"], "prev_close": q["pc"], "day_pct": q["dp"], "high": q["h"], "low": q["l"],
            "at": datetime.fromtimestamp(q.get("t") or 0, UTC).isoformat(timespec="seconds")}


def _pct(a: float, b: float) -> float:
    return round((a / b - 1) * 100, 2)


def stats(bars: list[tuple[str, float]]) -> dict:
    closes = [c for _, c in bars]
    if len(closes) < 2:
        return {}
    last, prev = closes[-1], closes[-2]
    hi, lo = max(closes[-252:]), min(closes[-252:])
    out = {"date": bars[-1][0], "close": round(last, 4), "prev_close": round(prev, 4), "day_pct": _pct(last, prev),
           "high_52w": round(hi, 4), "low_52w": round(lo, 4), "from_high_pct": _pct(last, hi)}
    if len(closes) >= 6:
        out["week_pct"] = _pct(last, closes[-6])
    if len(closes) >= 22:
        out["month_pct"] = _pct(last, closes[-22])
    for n in (50, 200):
        if len(closes) >= n:
            ma = sum(closes[-n:]) / n
            out[f"ma{n}"] = round(ma, 4)
            out[f"vs_ma{n}_pct"] = _pct(last, ma)
    return out


def key(ticker: str) -> str:
    return f"prices/{ticker}.json"


def snapshot_close(store: Storage, ticker: str) -> dict:
    data = read_json(store, key(ticker)) or {}
    data["stats"] = stats(yahoo_daily(ticker))
    data["stats_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    write_json(store, key(ticker), data)
    return data


def record_quote(store: Storage, ticker: str) -> dict:
    data = read_json(store, key(ticker)) or {}
    data["quote"] = finnhub_quote(ticker)
    write_json(store, key(ticker), data)
    return data


def latest(store: Storage, ticker: str) -> dict:
    """{"price", "day_pct", "as_of", "stats"} from the newest of quote / close snapshot."""
    data = read_json(store, key(ticker)) or {}
    q, s = data.get("quote") or {}, data.get("stats") or {}
    if q and (not s or q["at"][:10] >= s.get("date", "")):
        return {"price": q["price"], "day_pct": q["day_pct"], "as_of": q["at"], "stats": s}
    if s:
        return {"price": s["close"], "day_pct": s["day_pct"], "as_of": s["date"], "stats": s}
    return {}
