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
{thesis}{competitors}{exclude}{known}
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
     // Scheduling announcements (an earnings date, a conference appearance) are 1 at most.
  "direction": "helps"|"hurts"|"neutral"|"unclear",   // for this investor's position / thesis
  "summary": "one plain sentence: what happened (and why it matters to them if obvious)",
  "same_as": <number of an EARLIER item in this list reporting the same event, else null>,
  "story": "<K-id of a KNOWN STORY this item is about, else null>",
  "new_development": true | false}}
     // Big stories run for days across every outlet. If an item covers a KNOWN STORY (or an earlier item), it is
     // a repeat — rewordings, other outlets, recaps, analysis, reactions, "what it means" pieces are all repeats.
     // new_development = true ONLY when the situation itself CHANGED (talks → deal signed or called off, a
     // regulator acts, a deal is revised). More detail on the same event — the price/fee being reported, extra
     // figures, confirmation of a rumor, the same deal from another outlet — is NOT a new development.
Return a JSON array, nothing else."""

KNOWN = """
KNOWN STORIES (already reported to them — do not treat as new):
{lines}
"""


def _items_block(items: list[Item]) -> str:
    lines = []
    for n, it in enumerate(items, 1):
        body = f" — {it.text[:400]}" if it.text and it.text not in it.title else ""
        comp = f" [competitor search: {it.extra['competitor']}]" if it.extra.get("competitor") else ""
        lines.append(f"{n}. ({it.source}, {it.published[:10]}){comp} {it.title}{body}")
    return "\n".join(lines)


def known_block(known: list[dict]) -> str:
    """known: [{"key": "K1", "summary", "first", "watch"?}] — this company's recent stories + recent alerts."""
    if not known:
        return ""
    lines = [f"{k['key']}. ({k.get('first', '')[:10]}{', ' + k['watch'] if k.get('watch') else ''}) {k['summary']}"
             for k in known]
    return KNOWN.format(lines="\n".join(lines))


def build_prompt(w: Watch, items: list[Item], known: list[dict] | None = None) -> str:
    return PROMPT.format(
        known=known_block(known or []),
        label=w.label(), domain=f" — website {w.domain}" if w.domain else "",
        rel=REL_LABEL.get(w.relationship, w.relationship), lens=LENS.get(w.relationship, LENS["interest"]),
        thesis=f"Their thesis: {w.thesis}\n" if w.thesis else "",
        competitors=f"Competitors they track: {', '.join(w.competitors)}\n" if w.competitors else "",
        exclude=f"Ignore items about: {', '.join(w.exclude_terms)}\n" if w.exclude_terms else "",
        items=_items_block(items))


def apply(w: Watch, items: list[Item], results: list[dict], model: str, known: list[dict] | None = None) -> None:
    by_i = {int(r.get("i", 0)): r for r in results if isinstance(r, dict)}
    known_ids = {k["key"]: k["story"] for k in known or []}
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
        it.story = it.id
        key = str(r.get("story") or "").strip()
        dup = r.get("same_as")
        if key in known_ids and it.about != "unrelated":
            it.story = known_ids[key]
            it.repeat = not bool(r.get("new_development"))
        elif isinstance(dup, int) and 0 < dup < n and by_i.get(dup, {}).get("about") != "unrelated":
            it.extra["same_as"] = items[dup - 1].id
            it.story = items[dup - 1].story or items[dup - 1].id
            it.repeat = True                 # the earlier item carries the story
            it.materiality = 0
        it.direction = r.get("direction") or "unclear"
        it.summary = (r.get("summary") or it.title).strip()
        it.triaged_by = model


def triage(w: Watch, items: list[Item], *, override: str | None = None, chunk: int = 20,
           known: list[dict] | None = None) -> dict:
    """Fills triage fields in place. Returns metering info. `known`: see known_block (each also has "story")."""
    total = {"cost_usd": 0.0, "calls": 0, "model": None}
    known = list(known or [])
    for start in range(0, len(items), chunk):
        part = items[start:start + chunk]
        text, meta = converse("triage", [{"text": build_prompt(w, part, known)}], system=SYSTEM, override=override)
        total["calls"] += 1
        total["model"] = meta["model"]
        total["cost_usd"] += meta["cost_usd"] or 0
        try:
            results = parse_json(text)
        except ValueError:
            log.warning("triage: unparseable reply for %s: %s", w.id, text[:300])
            continue
        apply(w, part, results if isinstance(results, list) else [results], meta["model"], known)
        for it in part:                      # later chunks see this chunk's new stories
            if it.triaged_by and it.materiality >= 1 and not it.repeat and it.about != "unrelated":
                known.append({"key": f"K{len(known) + 1}", "story": it.story, "summary": it.summary,
                              "first": it.published})
    return total


GATE = """We already sent these alerts about {label} recently:
{alerts}

New alert candidate: {summary}
Headline: {title}

Is the candidate about the SAME underlying event/deal/announcement as any alert above — even if it adds
details, figures, outlets, or analysis? Answer "different" only if it is a separate event, or the situation itself
changed (e.g. a deal was signed or called off since the earlier alert).
Reply with JSON only: {{"same_as": <number of the matching alert> or null}}"""


def already_alerted(w: Watch, item: dict, recent: list[dict], *, override: str | None = None) -> int | None:
    """Last check before an alert goes out: one focused question instead of a judgment buried in a batch.
    Returns the number of the matching recent alert, else None. Fails open (None) on model trouble."""
    if not recent:
        return None
    lines = "\n".join(f"{n}. ({a.get('sk', '')[:10]}) {a.get('summary', '')}" for n, a in enumerate(recent, 1))
    prompt = GATE.format(label=w.label(), alerts=lines, summary=item.get("summary") or item.get("title", ""),
                         title=item.get("title", ""))
    try:
        text, _meta = converse("triage", [{"text": prompt}], system=SYSTEM, override=override)
        n = parse_json(text).get("same_as")
    except Exception as e:  # noqa: BLE001 — never lose an alert because the check failed
        log.warning("alert gate failed for %s: %s", w.id, e)
        return None
    return n if isinstance(n, int) and 1 <= n <= len(recent) else None


def importance(w: Watch, it: Item) -> int:
    cfg = load_config("news")["importance"]
    weight = cfg["weight"].get(w.relationship, 0.4)
    if it.about == "competitor":
        weight *= cfg["competitor_factor"]
    return round(it.materiality / 3 * weight * 100)
