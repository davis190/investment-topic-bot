"""Per-source fetchers → Items. Each fetcher is independent; a failing source never blocks the others."""

from __future__ import annotations

import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from invbot.news.items import Item, clean, item_id, strip_publisher
from invbot.settings import load_config
from invbot.sources.http import client, sec_client
from invbot.watches.model import Watch

log = logging.getLogger(__name__)
CORP_SUFFIX = re.compile(r",?\s+(inc\.?|corp(oration)?\.?|co\.?|ltd\.?|plc|holdings?|group|n\.?v\.?|s\.?a\.?|"
                         r"incorporated|company|pbc|llc|l\.?p\.?|class [a-c])$", re.IGNORECASE)


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def _rss_date(text: str | None) -> str:
    try:
        return _iso(parsedate_to_datetime(text or ""))
    except (TypeError, ValueError):
        return _iso(datetime.now(UTC))


def parse_rss(body: bytes, watch_id: str, source: str) -> list[Item]:
    root = ET.fromstring(body)
    out = []
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        pub = (it.findtext("source") or "").strip()
        out.append(Item(id=item_id(link or title), watch_id=watch_id, source=pub or source,
                        title=title, text=clean(it.findtext("description"))[:800], url=link or None,
                        published=_rss_date(it.findtext("pubDate"))))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    for e in root.iter("{http://www.w3.org/2005/Atom}entry"):
        title = clean(e.findtext("a:title", namespaces=ns))
        link_el = e.find("a:link", ns)
        link = link_el.get("href") if link_el is not None else ""
        when = e.findtext("a:updated", namespaces=ns) or e.findtext("a:published", namespaces=ns)
        try:
            published = _iso(datetime.fromisoformat(when)) if when else _iso(datetime.now(UTC))
        except ValueError:
            published = _iso(datetime.now(UTC))
        out.append(Item(id=item_id(link or title), watch_id=watch_id, source=source, title=title,
                        text=clean(e.findtext("a:summary", namespaces=ns))[:800], url=link or None,
                        published=published))
    return out


def short_name(name: str) -> str:
    prev = None
    while prev != name:
        prev, name = name, CORP_SUFFIX.sub("", name).strip()
    return name


def google_query(w: Watch, *, name: str | None = None) -> str:
    if name:                                      # competitor lookup
        return f'"{name}"'
    terms = [f'"{short_name(w.name)}"'] + [f'"{a}"' for a in w.aliases]
    if w.domain and not w.ticker:
        terms.append(f'"{w.domain}"')
    q = " OR ".join(terms)
    if len(terms) > 1:
        q = f"({q})"
    q +="".join(f' -"{x}"' for x in w.exclude_terms)
    return q


def google_news(w: Watch, *, name: str | None = None, days: int | None = None) -> list[Item]:
    days = days or load_config("news")["google_news_days"]
    q = urllib.parse.quote(f"{google_query(w, name=name)} when:{days}d")
    url = f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en"
    resp = client().get(url)
    resp.raise_for_status()
    items = parse_rss(resp.content, w.id, "Google News")
    for it in items:
        it.title = strip_publisher(it.title)
        it.text = ""                 # Google's description is just the title + publisher again
        if name:
            it.extra["competitor"] = name
    return items


def yahoo_rss(w: Watch) -> list[Item]:
    url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={w.ticker}&region=US&lang=en-US"
    resp = client().get(url)
    resp.raise_for_status()
    return parse_rss(resp.content, w.id, "Yahoo Finance")


def finnhub_news(w: Watch, now: datetime | None = None, days: int = 2) -> list[Item]:
    from invbot.secrets import finnhub_key

    now = now or datetime.now(UTC)
    frm = (now - timedelta(days=days)).date().isoformat()
    url = (f"https://finnhub.io/api/v1/company-news?symbol={w.ticker}&from={frm}&to={now.date().isoformat()}"
           f"&token={finnhub_key()}")
    resp = client().get(url)
    resp.raise_for_status()
    out = []
    for r in resp.json()[:60]:
        out.append(Item(id=item_id(r.get("url") or r.get("headline")), watch_id=w.id,
                        source=r.get("source") or "Finnhub", title=clean(r.get("headline")),
                        text=clean(r.get("summary"))[:800], url=r.get("url"),
                        published=_iso(datetime.fromtimestamp(r.get("datetime") or 0, UTC))))
    return out


def edgar_filings(w: Watch, since: datetime) -> list[Item]:
    """Recent material filings, rule-triaged from form type / 8-K item codes (no model call)."""
    cfg = load_config("news")["edgar"]
    resp = sec_client().get(f"https://data.sec.gov/submissions/CIK{w.cik}.json")
    resp.raise_for_status()
    rec = resp.json()["filings"]["recent"]
    out = []
    for i, form in enumerate(rec["form"]):
        filed = datetime.fromisoformat(rec["filingDate"][i]).replace(tzinfo=UTC)
        if filed < since.replace(hour=0, minute=0, second=0, microsecond=0):
            break                                   # newest first
        acc = rec["accessionNumber"][i]
        url = (f"https://www.sec.gov/Archives/edgar/data/{int(w.cik)}/{acc.replace('-', '')}/"
               f"{rec['primaryDocument'][i]}")
        if form in ("8-K", "8-K/A"):
            codes = [c.strip() for c in (rec.get("items", [""] * (i + 1))[i] or "").split(",") if c.strip()]
            mat = max((cfg["items_8k"].get(c, 0) for c in codes), default=1)
            desc = f"8-K items {', '.join(codes)}" if codes else "8-K"
        elif form in cfg["forms"]:
            mat, desc = cfg["forms"][form], form
        else:
            continue
        acc_time = rec.get("acceptanceDateTime", [None] * (i + 1))[i]
        published = _iso(datetime.fromisoformat(acc_time)) if acc_time else _iso(filed)
        out.append(Item(id=item_id("edgar", acc), watch_id=w.id, source="SEC EDGAR", kind="filing",
                        title=f"{w.label()} filed {desc}", text=rec.get("primaryDocDescription", [""] * (i + 1))[i]
                        or "", url=url, published=published, about="company", event="filing", materiality=mat,
                        direction="unclear", summary=f"Filed {desc}" + (f" — {describe_8k(codes)}"
                                                                        if form.startswith("8-K") and codes else ""),
                        triaged_by="rule"))
    return out


ITEM_NAMES = {"1.01": "material agreement", "1.02": "agreement terminated", "1.03": "bankruptcy",
              "2.01": "acquisition/disposition completed", "2.02": "earnings results", "2.03": "new debt",
              "2.05": "restructuring costs", "2.06": "impairment", "3.01": "delisting notice",
              "3.02": "unregistered share sale", "4.01": "auditor change", "4.02": "prior financials unreliable",
              "5.01": "change in control", "5.02": "executive/director change", "5.03": "bylaw change",
              "5.07": "shareholder vote results", "7.01": "Reg FD disclosure", "8.01": "other event",
              "9.01": "exhibits"}


def describe_8k(codes: list[str]) -> str:
    return ", ".join(ITEM_NAMES.get(c, c) for c in codes if c != "9.01") or "exhibits only"


def discover_feeds(domain: str) -> list[str]:
    """RSS/Atom autodiscovery on the homepage + /blog and /news (private companies' newsrooms)."""
    found = []
    for path in ("", "/blog", "/news", "/newsroom"):
        try:
            resp = client().get(f"https://{domain}{path}")
        except Exception as e:  # noqa: BLE001 — unreachable pages just mean no feed there
            log.debug("feed discovery %s%s: %s", domain, path, e)
            continue
        if resp.status_code != 200:
            continue
        for m in re.finditer(r"<link[^>]+>", resp.text[:200_000], re.IGNORECASE):
            tag = m.group(0)
            if re.search(r"application/(rss|atom)\+xml", tag, re.IGNORECASE):
                href = re.search(r'href=["\']([^"\']+)', tag)
                if href:
                    found.append(urllib.parse.urljoin(str(resp.url), html_unescape(href.group(1))))
    return list(dict.fromkeys(found))[:3]


def html_unescape(s: str) -> str:
    import html

    return html.unescape(s)


def feed(w: Watch, url: str) -> list[Item]:
    resp = client().get(url)
    resp.raise_for_status()
    return parse_rss(resp.content, w.id, w.domain or "company feed")
