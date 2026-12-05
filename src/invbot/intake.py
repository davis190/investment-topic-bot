"""Plain-language messages (and screenshots) → what the person wants, via the `intake` model.

One call decides: a list change (add rows and/or edit ops — always shown on a confirm card), a read-only
command (list/show/status), or a question for the analyst. The model only translates; `commands.py`
validates and does all arithmetic (e.g. weighted-average cost when someone buys more).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from invbot.models import converse, parse_json
from invbot.watches.model import REL_ALIASES, TRIGGERS
from invbot.watches.parse import Row

SYSTEM = "You turn a person's Slack message (and any screenshots) into structured actions. Reply with JSON only."

SET_FIELDS = ("relationship", "thesis", *TRIGGERS, "cadence", "channel", "domain", "name", "aliases",
              "competitors", "exclude")
READ_COMMANDS = ("list", "show", "status", "sources", "help")

PROMPT = """The person uses an investment news bot that tracks a list of companies. Relationships:
holding (owns shares) · buy_watch (considering buying) · private (invested in a private company) · interest (following)

Their current list (id | name | relationship | position):
{watchlist}
{history}
New message: {text}

Decide what they want:
- "change": add companies and/or edit ones on the list (including a brokerage positions screenshot).
- "read": see their list or one company's settings, bot status, source health, or help.
- "question": anything else — news, prices, analysis, opinions, chit-chat.

Reply with JSON:
{{"intent": "change" | "read" | "question",
  "rows": [ companies NOT on the list to add:
    {{"ticker": "NVDA" or null, "name": "...", "relationship": "holding|buy_watch|private|interest" or null,
      "shares": number or null, "cost_basis": per-share cost or null, "domain": "example.com" or null}} ],
  "ops": [ edits to companies ON the list ("company" = its id):
    {{"op": "remove", "company": id}}
    {{"op": "set", "company": id, "field": one of {fields}, "value": "text"}}
    {{"op": "position", "company": id, "shares": total shares, "cost_basis": per-share cost}}   (replace)
    {{"op": "bought", "company": id, "shares": n, "price": per-share price or null}}          (add to position)
    {{"op": "sold", "company": id, "shares": n or null for everything}} ],
  "command": for "read" only — "list", "list holding|buy_watch|private|interest", "show <id>", "status",
             "sources", or "help"}}

Rules:
- Only use what is stated or visible. Never guess tickers for private companies.
- A brokerage positions screenshot means relationship "holding"; companies already on the list become
  "position" ops, new ones become rows. cost_basis is PER SHARE — if only a total is shown, give the total
  and the share count as stated; do not do other arithmetic.
- "bought more"/"sold some" of a listed company → bought/sold ops (the bot does the math). Sold everything →
  {{"op": "sold", "shares": null}} plus a relationship set only if they say what it should become.
- Trigger values are plain numbers: buy_below/trim_above/stop_below are prices, move_pct is a percent.
  cadence examples: daily, weekdays, weekly, "M/W/F 7am", default. aliases/competitors/exclude are
  comma-separated; "none" clears. thesis "none" clears.
- Use the conversation so far to resolve "it", "that one", "yes do that".
- For "read" and "question", rows and ops are []."""


@dataclass
class Route:
    intent: str = "question"
    rows: list[Row] = field(default_factory=list)
    ops: list[dict] = field(default_factory=list)
    command: str | None = None


def _rows(raw: list[dict]) -> list[Row]:
    rows = []
    for r in raw or []:
        ident = (r.get("ticker") or r.get("name") or "").strip()
        if not ident:
            continue
        rel = REL_ALIASES.get(str(r.get("relationship") or "").lower())
        row = Row(raw=f"{r.get('name') or ident}", name_tokens=[ident] if r.get("ticker") else ident.split(),
                  relationship=rel, domain=(r.get("domain") or None))
        if r.get("shares"):
            row.shares = float(r["shares"])
            row.cost_basis = float(r["cost_basis"]) if r.get("cost_basis") else None
            row.relationship = "holding"
        rows.append(row)
    return rows


def route(text: str, images: list[dict] | None = None, *, watchlist: list[dict] | None = None,
          history: str | None = None) -> Route:
    """images: [{"format": "png", "bytes": b"..."}]; watchlist: [{"id", "name", "relationship", "position"}]."""
    wl = "\n".join(f"{w['id']} | {w['name']} | {w['relationship']} | {json.dumps(w.get('position'))}"
                   for w in watchlist or []) or "(empty)"
    hist = f"\nConversation so far:\n{history[-3000:]}\n" if history else ""
    content: list[dict] = [{"text": PROMPT.format(watchlist=wl, history=hist, fields="|".join(SET_FIELDS),
                                                  text=text or "(no text — see screenshot)")}]
    for img in images or []:
        content.append({"image": {"format": img["format"], "source": {"bytes": img["bytes"]}}})
    reply, _meta = converse("intake", content, system=SYSTEM)
    data = parse_json(reply)
    intent = data.get("intent") if data.get("intent") in ("change", "read", "question") else "question"
    ops = [o for o in data.get("ops") or [] if isinstance(o, dict) and o.get("op")]
    return Route(intent=intent, rows=_rows(data.get("rows")), ops=ops, command=data.get("command"))


def extract(text: str, images: list[dict] | None = None) -> tuple[str, list[Row]]:
    """Back-compat for `/inv add` lines that don't fit the short format: rows only."""
    r = route(text, images)
    return ("add" if r.rows else "other"), r.rows
