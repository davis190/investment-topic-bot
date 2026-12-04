"""Triage: one model call per company per run, over that company's new items.

The model decides what each item is about and how much it matters *to this person's relationship with the
company*; importance and routing are computed in code from that.
"""

from __future__ import annotations

import logging

from invbot.models import converse, parse_json
from invbot.news.items import Item
from invbot.settings import load_config
from invbot.watches.model import REL_LABEL, Watch

log = logging.getLogger(__name__)

SYSTEM = """You triage company news for one private investor. Be strict: most items are noise.
Only use what the item text says; never add facts. Reply with JSON only."""

LENS = {
    "holding": "They OWN shares. They care about anything that changes the investment case: earnings and "
               "guidance, major contracts or customer wins/losses, M&A, leadership changes, regulation, lawsuits, "
               "big analyst moves, and anything that confirms or breaks their thesis.",
    "buy_watch": "They are WATCHING TO BUY. They care about entry points and the investment case: earnings, "
                 "guidance, sell-offs and why, M&A, major product or customer news.",
    "private": "They are an INVESTOR IN THIS PRIVATE COMPANY. They care about funding rounds and valuation, "
               "acquisitions, major customers or partnerships, product launches, leadership changes, layoffs, "
               "lawsuits, regulation, and competitors raising money, launching, or failing.",
    "interest": "They are GENERALLY INTERESTED. Only notable company-level developments matter.",
}

PROMPT = """Company: {label}{domain}
Relationship: {rel}. {lens}
{thesis}{competitors}{exclude}
Items (numbered):
{items}

For EVERY item return one object:
{{"i": <number>,
  "about": "company" | "competitor" | "unrelated",
     // "unrelated" = a different entity with a similar name, a passing mention, a generic market/listicle piece
     // ("stocks to buy", "top 10 AI stocks"), or price-chatter with no news
  "competitor": "<name>" (only when about = competitor),
  "event": "earnings"|"guidance"|"funding"|"m&a"|"product"|"customer"|"partnership"|"leadership"|"legal"|
           "regulation"|"layoffs"|"analyst"|"insider"|"filing"|"market_move"|"other",
  "materiality": 0|1|2|3,
     // 3 = changes the investment case (earnings surprise, guidance change, acquisition, big funding round or
     //     valuation change, CEO exit, major lawsuit/regulatory action, thesis-breaking news)
     // 2 = clearly relevant development worth reading today
     // 1 = minor but on-topic
     // 0 = noise, opinion pieces, recaps, unrelated
  "direction": "helps"|"hurts"|"neutral"|"unclear",   // for this investor's position / thesis
  "summary": "one plain sentence: what happened (and why it matters to them if obvious)",
  "same_as": <number of an EARLIER item reporting the same event, else null>}}
Return a JSON array, nothing else."""


def _items_block(items: list[Item]) -> str:
    lines = []
    for n, it in enumerate(items, 1):
        body = f" — {it.text[:400]}" if it.text and it.text not in it.title else ""
        comp = f" [competitor search: {it.extra['competitor']}]" if it.extra.get("competitor") else ""
        lines.append(f"{n}. ({it.source}, {it.published[:10]}){comp} {it.title}{body}")
    return "\n".join(lines)


def build_prompt(w: Watch, items: list[Item]) -> str:
    return PROMPT.format(
        label=w.label(), domain=f" — website {w.domain}" if w.domain else "",
        rel=REL_LABEL.get(w.relationship, w.relationship), lens=LENS.get(w.relationship, LENS["interest"]),
        thesis=f"Their thesis: {w.thesis}\n" if w.thesis else "",
        competitors=f"Competitors they track: {', '.join(w.competitors)}\n" if w.competitors else "",
        exclude=f"Ignore items about: {', '.join(w.exclude_terms)}\n" if w.exclude_terms else "",
        items=_items_block(items))


def apply(w: Watch, items: list[Item], results: list[dict], model: str) -> None:
    by_i = {int(r.get("i", 0)): r for r in results if isinstance(r, dict)}
    for n, it in enumerate(items, 1):
        r = by_i.get(n)
        if not r:
            continue
        it.about = r.get("about") or "unrelated"
        it.subject = r.get("competitor")
        it.event = r.get("event")
        try:
            it.materiality = max(0, min(3, int(r.get("materiality") or 0)))
        except (TypeError, ValueError):
            it.materiality = 0
        if it.about == "unrelated":
            it.materiality = 0
        dup = r.get("same_as")
        if isinstance(dup, int) and 0 < dup < n and by_i.get(dup, {}).get("about") != "unrelated":
            it.extra["same_as"] = items[dup - 1].id
            it.materiality = 0               # the earlier item carries the story
        it.direction = r.get("direction") or "unclear"
        it.summary = (r.get("summary") or it.title).strip()
        it.triaged_by = model


def triage(w: Watch, items: list[Item], *, override: str | None = None, chunk: int = 20) -> dict:
    """Fills triage fields in place. Returns metering info."""
    total = {"cost_usd": 0.0, "calls": 0, "model": None}
    for start in range(0, len(items), chunk):
        part = items[start:start + chunk]
        text, meta = converse("triage", [{"text": build_prompt(w, part)}], system=SYSTEM, override=override)
        total["calls"] += 1
        total["model"] = meta["model"]
        total["cost_usd"] += meta["cost_usd"] or 0
        try:
            results = parse_json(text)
        except ValueError:
            log.warning("triage: unparseable reply for %s: %s", w.id, text[:300])
            continue
        apply(w, part, results if isinstance(results, list) else [results], meta["model"])
    return total


def importance(w: Watch, it: Item) -> int:
    cfg = load_config("news")["importance"]
    weight = cfg["weight"].get(w.relationship, 0.4)
    if it.about == "competitor":
        weight *= cfg["competitor_factor"]
    return round(it.materiality / 3 * weight * 100)
