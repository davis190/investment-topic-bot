"""Free text and screenshots → add-rows via the `intake` model. Rows go through the same resolve + confirm card."""

from __future__ import annotations

from invbot.models import converse, parse_json
from invbot.watches.model import REL_ALIASES
from invbot.watches.parse import Row

SYSTEM = "You turn a person's message (and any screenshots) into structured rows. Reply with JSON only."

PROMPT = """The person manages a watch list of companies for an investment news bot. Relationships:
- holding: they own shares        - buy_watch: considering buying
- private: they invested in a private company        - interest: just following it
Decide whether this message asks to ADD or UPDATE companies on the list (including a brokerage/positions
screenshot), or is something else (a question, chit-chat).

Message: {text}

Reply with JSON:
{{"intent": "add" | "other",
  "rows": [{{"ticker": "NVDA" or null, "name": "company name", "relationship": "holding|buy_watch|private|interest"
             or null, "shares": number or null, "cost_basis": per-share cost or null, "domain": "example.com" or null}}]}}
Rules: only include what is stated or visible. A brokerage positions screenshot means relationship "holding".
cost_basis is PER SHARE — if only a total cost is shown, divide by shares. Never guess tickers for private
companies. For an "other" message return "rows": []."""


def extract(text: str, images: list[dict] | None = None) -> tuple[str, list[Row]]:
    """images: [{"format": "png", "bytes": b"..."}]. Returns (intent, rows)."""
    content: list[dict] = [{"text": PROMPT.format(text=text or "(no text — see screenshot)")}]
    for img in images or []:
        content.append({"image": {"format": img["format"], "source": {"bytes": img["bytes"]}}})
    reply, _meta = converse("intake", content, system=SYSTEM)
    data = parse_json(reply)
    rows = []
    for r in data.get("rows") or []:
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
    return data.get("intent", "other"), rows
