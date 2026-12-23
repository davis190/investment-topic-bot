"""Q&A analyst: one Bedrock Converse tool-use loop (no framework). Tools are deterministic; the model explains.

Guardrails in code: every $/% figure in the answer must appear in tool output (one retry, then a ⚠️ note),
and a per-question web-search budget.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from invbot.models import _bedrock, cost_usd, role_config
from invbot.watches.model import REL_LABEL, Watch

log = logging.getLogger(__name__)
MAX_TURNS = 8
WEB_SEARCH_USD = 0.007

SYSTEM = """You are an investment research assistant in Slack for one person's small "fun money" portfolio.
Today is {today}. Their watch list: {watchlist}
{prefs}
Rules:
- Use tools for every fact. Never invent prices, percentages, P/L, dates, filings, or news. Quote numbers exactly
  as tools return them (rounding is fine). If a tool lacks data, say what's missing.
- Links in tool results are ids like L3. Cite news and web results as <L3|Source name> — never write raw URLs.
- Never say "buy now" or "sell now". You may say "worth considering adding/trimming" or "review your thesis",
  always with the reasons from the data. Separate facts (tools) from your judgment.
- Relate news to their relationship with the company (holding, watching to buy, private investor, interested)
  and to their thesis when one is set.
- Be brief and phone-friendly: lead with the answer, then 2–6 bullets. Slack mrkdwn (*bold*, no # headers).
- Check stored news (get_news) before searching; use web_search only when stored news can't answer."""

TOOLS = [
    ("list_watches", "The person's tracked companies with relationship, ticker, and whether a position is set.", {}),
    ("get_company", ("Watch details (thesis, triggers, competitors) plus latest price, day %, 52-week stats, "
     "moving averages, and position value/P&L. Works for any SEC-listed ticker too."),
     {"company": ("string", "name, ticker, or watch id")}),
    ("get_news", ("Triaged stored news for a company, newest first, with materiality (0-3), direction vs their "
     "thesis, summary, source, and URL."),
     {"company": ("string", "name, ticker, or watch id"), "days": ("integer", "look-back days (default 7)")}),
    ("get_filings", "Recent SEC filings (8-K items described, 10-Q/10-K, 13D, S-1) for a public company.",
     {"company": ("string", "name, ticker, or watch id"), "days": ("integer", "look-back days (default 60)")}),
    ("get_fundamentals", ("Key metrics (valuation, margins, growth, 52-week range), analyst recommendation trends, "
     "and the next earnings date for a public company."),
     {"company": ("string", "name, ticker, or watch id")}),
    ("search_news", "Live Google News search (headlines, source, date, URL). Free; use for anything not stored.",
     {"query": ("string", "search query"), "days": ("integer", "look-back days (default 7)")}),
    ("web_search", ("Live web search with page text excerpts (limited per question). Use when headlines aren't "
     "enough."), {"query": ("string", "search query"), "days": ("integer", "look-back days (default 30)")}),
    ("remember", ("Save a lasting preference the person states about how you should answer or what they care "
     "about (e.g. 'ignore analyst price targets')."), {"preference": ("string", "the preference, one sentence")}),
]


def tool_config() -> dict:
    specs = []
    for name, desc, params in TOOLS:
        props = {k: {"type": t, "description": d} for k, (t, d) in params.items()}
        required = [k for k in params if k not in ("days",)]
        specs.append({"toolSpec": {"name": name, "description": desc,
                                   "inputSchema": {"json": {"type": "object", "properties": props,
                                                            "required": required}}}})
    return {"tools": specs}


@dataclass
class Ctx:
    registry: object
    store: object
    tickers: callable
    web_budget: int = 4
    web_used: int = 0
    cost: float = 0.0
    tool_text: list[str] = field(default_factory=list)
    tools_called: list[str] = field(default_factory=list)
    model: str | None = None
    links: dict[str, str] = field(default_factory=dict)      # "L3" → url (keeps long URLs out of the prompt)

    def alias(self, url: str) -> str:
        for k, v in self.links.items():
            if v == url:
                return k
        key = f"L{len(self.links) + 1}"
        self.links[key] = url
        return key


# ── tools ─────────────────────────────────────────────────────────────────────

def resolve(ctx: Ctx, ref: str) -> Watch | None:
    w = ctx.registry.find(ref)
    if w:
        return w
    from invbot.sources.sec import lookup
    from invbot.watches.resolve import _title

    hit = lookup(ctx.tickers(), ref)
    if hit:
        return Watch(id=hit["ticker"].lower(), name=_title(hit["name"]), ticker=hit["ticker"], cik=hit["cik"],
                     relationship="interest")
    return None


def _not_found(ref: str) -> dict:
    return {"error": f"no tracked company or SEC ticker matches '{ref}'"}


def t_list_watches(ctx: Ctx) -> dict:
    return {"watches": [{"id": w.id, "company": w.label(), "relationship": REL_LABEL[w.relationship],
                         "position": bool(w.position)} for w in ctx.registry.all()]}


def t_get_company(ctx: Ctx, company: str) -> dict:
    from invbot.signals import position_summary
    from invbot.sources import prices

    w = resolve(ctx, company)
    if not w:
        return _not_found(company)
    tracked = ctx.registry.get(w.id) is not None
    out = {"company": w.label(), "tracked": tracked, "relationship": REL_LABEL[w.relationship] if tracked else None,
           "thesis": w.thesis, "triggers": w.triggers or None, "competitors": w.competitors or None,
           "website": w.domain}
    if w.ticker:
        latest = prices.latest(ctx.store, w.ticker)
        stale = not latest or latest.get("as_of", "")[:10] < (datetime.now(UTC) - timedelta(days=4)).date().isoformat()
        try:
            if stale or not latest.get("stats"):
                prices.snapshot_close(ctx.store, w.ticker)
            prices.record_quote(ctx.store, w.ticker)
            latest = prices.latest(ctx.store, w.ticker)
        except Exception as e:  # noqa: BLE001
            out["price_error"] = str(e)
        if latest:
            out["price"] = {"last": latest["price"], "day_pct": latest["day_pct"], "as_of": latest["as_of"],
                            **{k: v for k, v in (latest.get("stats") or {}).items()
                               if k not in ("close", "prev_close", "day_pct", "date")}}
            out["position"] = position_summary(w, latest["price"]) if w.position else None
            if w.position and w.position.get("cost_basis"):
                out["position"]["cost_basis_per_share"] = w.position["cost_basis"]
    return out


def t_get_news(ctx: Ctx, company: str, days: int = 7) -> dict:
    from invbot.news import store as news_store

    w = resolve(ctx, company)
    if not w:
        return _not_found(company)
    if ctx.registry.get(w.id) is None:
        return {"company": w.label(), "note": "not tracked, so no stored news — use search_news", "items": []}
    items = news_store.items_since(w.id, datetime.now(UTC) - timedelta(days=min(int(days or 7), 60)))
    keys = ("published", "source", "about", "subject", "event", "materiality", "direction", "summary", "url")
    return {"company": w.label(), "items": [{k: i.get(k) for k in keys if i.get(k) is not None} for i in items[:25]]}


def t_get_filings(ctx: Ctx, company: str, days: int = 60) -> dict:
    from invbot.news.fetch import edgar_filings

    w = resolve(ctx, company)
    if not w or not w.cik:
        return _not_found(company) if not w else {"error": f"{w.label()} has no SEC filings on record"}
    since = datetime.now(UTC) - timedelta(days=min(int(days or 60), 365))
    return {"company": w.label(), "filings": [{"filed": f.published[:10], "what": f.summary, "url": f.url}
                                               for f in edgar_filings(w, since)][:20]}


FUNDAMENTAL_KEYS = ("marketCapitalization", "peTTM", "psTTM", "pbAnnual", "epsTTM", "revenueGrowthTTMYoy",
                    "epsGrowthTTMYoy", "grossMarginTTM", "operatingMarginTTM", "netProfitMarginTTM", "roeTTM",
                    "currentDividendYieldTTM", "beta", "52WeekHigh", "52WeekLow", "52WeekPriceReturnDaily",
                    "13WeekPriceReturnDaily", "totalDebt/totalEquityQuarterly")


def t_get_fundamentals(ctx: Ctx, company: str) -> dict:
    from invbot.secrets import finnhub_key
    from invbot.sources.http import client

    w = resolve(ctx, company)
    if not w or not w.ticker:
        return _not_found(company) if not w else {"error": f"{w.label()} isn't publicly traded"}
    key, base = finnhub_key(), "https://finnhub.io/api/v1"
    out = {"company": w.label()}
    try:
        m = client().get(f"{base}/stock/metric?symbol={w.ticker}&metric=all&token={key}").json().get("metric", {})
        out["metrics"] = {k: m[k] for k in FUNDAMENTAL_KEYS if m.get(k) is not None}
        out["metrics_units"] = "marketCapitalization in $M; growth/margins/returns in %"
    except Exception as e:  # noqa: BLE001
        out["metrics_error"] = str(e)
    try:
        rec = client().get(f"{base}/stock/recommendation?symbol={w.ticker}&token={key}").json()
        out["analyst_recommendations"] = rec[:3]
    except Exception as e:  # noqa: BLE001
        out["recommendations_error"] = str(e)
    try:
        today = datetime.now(UTC).date()
        cal = client().get(f"{base}/calendar/earnings?from={today}&to={today + timedelta(days=100)}"
                           f"&symbol={w.ticker}&token={key}").json().get("earningsCalendar", [])
        out["next_earnings"] = cal[-1] if cal else None
    except Exception as e:  # noqa: BLE001
        out["earnings_error"] = str(e)
    return out


def t_search_news(ctx: Ctx, query: str, days: int = 7) -> dict:
    import urllib.parse

    from invbot.news.fetch import parse_rss
    from invbot.news.items import strip_publisher
    from invbot.sources.http import client

    q = urllib.parse.quote(f"{query} when:{min(int(days or 7), 30)}d")
    resp = client().get(f"https://news.google.com/rss/search?q={q}&hl=en-US&gl=US&ceid=US:en")
    resp.raise_for_status()
    items = sorted(parse_rss(resp.content, "-", "Google News"), key=lambda i: i.published, reverse=True)[:10]
    return {"results": [{"title": strip_publisher(i.title), "source": i.source, "published": i.published[:16],
                         "url": i.url} for i in items]}


def t_web_search(ctx: Ctx, query: str, days: int = 30) -> dict:
    import boto3

    if ctx.web_used >= ctx.web_budget:
        return {"error": f"web search budget for this question used ({ctx.web_budget}) — answer with what you have"}
    ctx.web_used += 1
    ctx.cost += WEB_SEARCH_USD
    after = datetime.now(UTC) - timedelta(days=min(int(days or 30), 365))
    resp = boto3.client("bedrock-agentcore", region_name="us-east-1").invoke_web_search(
        webSearchId="web-search.v1", searchQuery=query[:200], maxResults=6,
        filters={"publishedDateFilter": {"publishedAfter": after}})
    out = []
    for r in resp.get("results", []):
        pub = r.get("publishedAt")
        out.append({"title": r.get("title"), "url": r.get("url"),
                    "published": pub.isoformat() if hasattr(pub, "isoformat") else pub,
                    "text": (r.get("text") or "")[:700]})
    return {"results": out}


def t_remember(ctx: Ctx, preference: str) -> dict:
    from invbot import state

    state.put("PREF", datetime.now(UTC).isoformat(), {"text": preference[:300]})
    return {"saved": preference}


IMPL = {"list_watches": t_list_watches, "get_company": t_get_company, "get_news": t_get_news,
        "get_filings": t_get_filings, "get_fundamentals": t_get_fundamentals, "search_news": t_search_news,
        "web_search": t_web_search, "remember": t_remember}


def run_tool(ctx: Ctx, name: str, args: dict) -> str:
    ctx.tools_called.append(name)
    try:
        result = IMPL[name](ctx, **args)
    except Exception as e:  # noqa: BLE001 — a tool failure becomes information for the model
        log.warning("tool %s failed: %s", name, e)
        result = {"error": f"{name} failed: {type(e).__name__}: {e}"}
    text = json.dumps(_alias_urls(ctx, result), default=str)[:12000]
    ctx.tool_text.append(text)
    return text


def _alias_urls(ctx: Ctx, obj):
    if isinstance(obj, dict):
        return {k: _alias_urls(ctx, v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_alias_urls(ctx, v) for v in obj]
    if isinstance(obj, str) and obj.startswith(("http://", "https://")):
        return ctx.alias(obj)
    return obj


def expand_links(text: str, links: dict[str, str]) -> str:
    """<L3|Reuters> → <https://…|Reuters>; a bare (L3) or [L3] becomes <url|source>. One pass, so inserted
    URLs are never rescanned."""
    def sub(m: re.Match) -> str:
        key = m.group(1) or m.group(2)
        if key not in links:
            return m.group(0)
        return f"<{links[key]}|" if m.group(1) else f"<{links[key]}|source>"

    return re.sub(r"<(L\d+)\||[\[(]?\b(L\d+)\b[\])]?", sub, text)


# ── grounding ─────────────────────────────────────────────────────────────────

_FIG = re.compile(r"(?:\$\s?-?[\d,]+(?:\.\d+)?\s?[KMBT]?)|(?:[-+−]?[\d,]+(?:\.\d+)?\s?%)")
_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?(?:[eE][-+]?\d+)?")
SCALE = {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}


def _parse_fig(s: str) -> tuple[float, int, float]:
    """'$1.2B' → (1.2, 1, 1e9); '-8.4%' → (8.4, 1, 1)."""
    scale = SCALE.get(s.strip()[-1].upper(), 1) if s.strip()[-1].upper() in SCALE else 1
    num = re.search(r"[\d,]+(?:\.\d+)?", s).group(0).replace(",", "")
    decimals = len(num.split(".")[1]) if "." in num else 0
    return abs(float(num)), decimals, scale


def ungrounded_figures(answer: str, tool_text: list[str]) -> list[str]:
    pool = [abs(float(n.replace(",", ""))) for t in tool_text for n in _NUM.findall(t)]
    missing = []
    for fig in _FIG.findall(answer):
        x, d, scale = _parse_fig(fig)
        if x == 0:
            continue
        ok = False
        for y in pool:
            for cand in (y, y / scale if scale != 1 else y, y * 1e6 / scale):   # $M metrics → $B text
                if round(cand, d) == x or abs(cand - x) <= max(0.006 * x, 0.5 * 10 ** -d):
                    ok = True
                    break
            if ok:
                break
        if not ok:
            missing.append(fig.strip())
    return list(dict.fromkeys(missing))


# ── loop ──────────────────────────────────────────────────────────────────────

def system_prompt(ctx: Ctx) -> str:
    from invbot import state

    watches = ", ".join(f"{w.label()} [{REL_LABEL[w.relationship]}]" for w in ctx.registry.all()) or "(empty)"
    try:
        prefs = [p["text"] for p in state.query("PREF")][-15:]
    except Exception:  # noqa: BLE001 — local/tests
        prefs = []
    pref_text = ("Their saved preferences:\n" + "\n".join(f"- {p}" for p in prefs)) if prefs else ""
    return SYSTEM.format(today=datetime.now(UTC).date().isoformat(), watchlist=watches, prefs=pref_text)


def _converse(ctx: Ctx, system: str, messages: list[dict], override: str | None) -> dict:
    import time

    from invbot.models import hub

    cfg = role_config("analyst", override)
    t0 = time.monotonic()
    try:
        resp = _bedrock().converse(modelId=cfg["model_id"], system=[{"text": system}], messages=messages,
                                   toolConfig=tool_config(),
                                   inferenceConfig={"maxTokens": cfg.get("max_tokens", 2000),
                                                    "temperature": cfg.get("temperature", 0.2)})
    except Exception:
        hub(cfg["model_id"], None, "analyst", t0, ok=False)
        raise
    hub(cfg["model_id"], resp.get("usage"), "analyst", t0)
    ctx.model = cfg["model_id"]
    ctx.cost += cost_usd(cfg["model_id"], resp.get("usage", {})) or 0
    return resp


def answer(ctx: Ctx, question: str, history: str | None = None, override: str | None = None) -> dict:
    from invbot.slackfmt import to_mrkdwn

    system = system_prompt(ctx)
    prompt = (f"Earlier in this Slack thread:\n{history}\n\nNew message: {question}" if history else question)
    messages: list[dict] = [{"role": "user", "content": [{"text": prompt}]}]
    text, retried = "", False
    for _turn in range(MAX_TURNS):
        resp = _converse(ctx, system, messages, override)
        msg = resp["output"]["message"]
        messages.append(msg)
        uses = [c["toolUse"] for c in msg["content"] if "toolUse" in c]
        if uses:
            messages.append({"role": "user", "content": [
                {"toolResult": {"toolUseId": u["toolUseId"], "content": [{"text": run_tool(ctx, u["name"], u.get("input") or {})}]}}
                for u in uses]})
            continue
        text = "".join(c.get("text", "") for c in msg["content"]).strip()
        missing = ungrounded_figures(text, ctx.tool_text)
        if missing and not retried:
            retried = True
            messages.append({"role": "user", "content": [{"text":
                f"These figures don't appear in any tool result: {', '.join(missing)}. Look them up with a tool, "
                "or remove them. Reply with the full corrected answer only."}]})
            continue
        break
    missing = ungrounded_figures(text, ctx.tool_text)
    out = expand_links(to_mrkdwn(text), ctx.links) or "_(no answer)_"
    if missing:
        out += f"\n\n:warning: _Unverified figures (not from my data): {', '.join(missing)}_"
    return {"text": out, "cost_usd": round(ctx.cost, 5), "tools": ctx.tools_called, "ungrounded": missing,
            "model": ctx.model}
