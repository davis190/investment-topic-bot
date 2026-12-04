"""Source health check — run from Lambda so we learn what cloud IPs can reach (ffagent hit 403s)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from invbot.sources.http import client, sec_client


@dataclass
class Probe:
    name: str
    url: str
    check: Callable[[bytes], bool]
    use: str
    sec: bool = False
    finnhub: bool = False


def _rss_items(body: bytes) -> bool:
    return body.count(b"<item>") + body.count(b"<entry>") > 0


PROBES = [
    Probe("SEC ticker map", "https://www.sec.gov/files/company_tickers.json", lambda b: b"NVDA" in b,
          "ticker → CIK", sec=True),
    Probe("SEC submissions", "https://data.sec.gov/submissions/CIK0001045810.json", lambda b: b"filings" in b,
          "8-K / 10-Q / Form 4 filings", sec=True),
    Probe("Google News RSS", "https://news.google.com/rss/search?q=NVIDIA+when:7d&hl=en-US&gl=US&ceid=US:en",
          _rss_items, "company, private and topic news"),
    Probe("Yahoo ticker RSS", "https://feeds.finance.yahoo.com/rss/2.0/headline?s=NVDA&region=US&lang=en-US",
          _rss_items, "ticker headlines"),
    Probe("Yahoo chart", "https://query1.finance.yahoo.com/v8/finance/chart/NVDA?range=1mo&interval=1d",
          lambda b: b'"timestamp"' in b, "daily bars (no Finnhub candles on free tier)"),
    Probe("Finnhub quote", "https://finnhub.io/api/v1/quote?symbol=NVDA", lambda b: b'"c":' in b,
          "quotes", finnhub=True),
    Probe("Finnhub company news", "https://finnhub.io/api/v1/company-news?symbol=NVDA&from={d7}&to={d0}",
          lambda b: b"headline" in b, "ticker news", finnhub=True),
    Probe("HN Algolia", "https://hn.algolia.com/api/v1/search_by_date?query=LLM&tags=story",
          lambda b: b'"hits"' in b, "topic news (tech)"),
    Probe("arXiv", "https://export.arxiv.org/api/query?search_query=all:llm&max_results=1",
          lambda b: b"<entry>" in b, "topic papers (AI)"),
]


def run_checks(now: datetime | None = None) -> list[dict]:
    from datetime import timedelta

    from invbot.secrets import finnhub_key

    now = now or datetime.now(UTC)
    fmt = {"d0": now.date().isoformat(), "d7": (now - timedelta(days=7)).date().isoformat()}
    results = []
    for p in PROBES:
        url = p.url.format(**fmt)
        try:
            if p.finnhub:   # append — httpx `params=` would replace the URL's own query string
                url += f"&token={finnhub_key()}"
            resp = (sec_client() if p.sec else client()).get(url)
            ok = resp.status_code == 200 and p.check(resp.content)
            results.append({"name": p.name, "use": p.use, "ok": ok, "status": resp.status_code,
                            "bytes": len(resp.content)})
        except Exception as e:  # noqa: BLE001 — any failure is a health result
            results.append({"name": p.name, "use": p.use, "ok": False, "status": None,
                            "error": type(e).__name__})
    return results


def format_results(results: list[dict], where: str = "Lambda") -> str:
    good = sum(r["ok"] for r in results)
    lines = [f"*Source health from {where}* — {good}/{len(results)} OK"]
    for r in results:
        icon = ":white_check_mark:" if r["ok"] else ":x:"
        detail = r.get("error") or f"HTTP {r['status']}"
        lines.append(f"{icon} {r['name']} — {r['use']}" + ("" if r["ok"] else f" (_{detail}_)"))
    return "\n".join(lines)
