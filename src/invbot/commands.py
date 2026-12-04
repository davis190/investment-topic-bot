"""`/inv` commands (also accepted as DM / @mention text). Pure logic: returns a Reply; handlers do Slack I/O."""

from __future__ import annotations

import re
import secrets as _secrets
from collections.abc import Callable
from dataclasses import dataclass

from invbot.watches import cadence
from invbot.watches.model import REL_ALIASES, REL_LABEL, RELATIONSHIPS, TRIGGERS, Watch
from invbot.watches.parse import POSITION_RE, Row, parse_add
from invbot.watches.registry import Registry
from invbot.watches.resolve import Candidate, resolve_row

PENDING_TTL = 86400
LIST_FIELDS = {"aliases": "aliases", "alias": "aliases", "competitors": "competitors",
               "competitor": "competitors", "exclude": "exclude_terms", "excludes": "exclude_terms"}


@dataclass
class Reply:
    text: str
    blocks: list | None = None


def money(x: float | None) -> str:
    return "—" if x is None else f"${x:,.2f}"


def shares(x: float) -> str:
    return f"{x:,.4f}".rstrip("0").rstrip(".")


def watch_line(w: Watch) -> str:
    bits = [REL_LABEL.get(w.relationship, w.relationship)]
    if w.position:
        bits.append(f"{shares(w.position['shares'])} sh @ {money(w.position.get('cost_basis'))}")
    if w.domain:
        bits.append(w.domain)
    bits.append(f"{w.effective_cadence} → #{w.effective_channel}")
    return f"*{w.label()}* — " + " · ".join(bits)


class Commands:
    def __init__(self, registry: Registry, tickers: Callable[[], dict], health: Callable[[], str] | None = None,
                 extractor: Callable[..., tuple[str, list[Row]]] | None = None):
        self.reg = registry
        self.tickers = tickers
        self.health = health
        self.extractor = extractor      # intake model: (text, images) -> (intent, rows)

    # ── dispatch ──────────────────────────────────────────────────────────────
    def run(self, text: str) -> Reply:
        text = (text or "").strip()
        sub, _, rest = text.partition(" ")
        sub = sub.lower() or "help"
        rest = rest.strip()
        handler = {
            "help": self.help, "add": self.add, "list": self.list, "ls": self.list, "show": self.show,
            "remove": self.remove, "rm": self.remove, "set": self.set, "position": self.position,
            "pos": self.position, "status": self.status, "sources": self.sources,
        }.get(sub)
        if handler is None:
            if self.extractor:          # "/inv I bought 10 nvda at 120" → intake model
                reply = self.free_text(text)
                if reply:
                    return reply
            return Reply(f"Unknown command `{sub}`.\n\n{HELP}")
        return handler(rest)

    def free_text(self, text: str, images: list[dict] | None = None) -> Reply | None:
        """Intake via the model. None when the message isn't an add/update request."""
        intent, rows = self.extractor(text, images)
        if intent != "add" or not rows:
            return None
        return self.add_rows(rows)

    def help(self, _rest: str = "") -> Reply:
        return Reply(HELP)

    # ── add (with confirm card) ───────────────────────────────────────────────
    def add(self, rest: str) -> Reply:
        if not rest:
            return Reply("Usage: `/inv add NVDA holding 12 @ 118.40` — one company per line, or a comma list "
                         "of tickers. Relationships: holding, watch, private, interest.")
        rows = parse_add(rest)
        if self.extractor and any(r.errors for r in rows):     # didn't fit the short format → let the model read it
            intent, model_rows = self.extractor(rest, None)
            if intent == "add" and model_rows:
                rows = model_rows
        return self.add_rows(rows)

    def add_rows(self, rows: list[Row]) -> Reply:
        tmap = self.tickers()
        existing = {w.id for w in self.reg.all()}
        cands = [resolve_row(r, tmap, existing) for r in rows]
        good = [c for c in cands if c.ok]
        token = _secrets.token_urlsafe(9)
        if good:
            self.reg.db.put(f"PENDING#{token}", "-", {"watches": [c.watch.to_item() for c in good]}, PENDING_TTL)
        return Reply(f"Add {len(good)} compan{'y' if len(good) == 1 else 'ies'}?",
                     blocks=confirm_blocks(cands, token if good else None))

    def confirm(self, token: str) -> Reply:
        item = self.reg.db.get(f"PENDING#{token}", "-")
        if not item:
            return Reply("That confirmation expired or was already used — run `/inv add` again.")
        self.reg.db.delete(f"PENDING#{token}", "-")
        saved = [self.reg.save(Watch.from_item(i)) for i in item["watches"]]
        lines = "\n".join(f"• {watch_line(w)}" for w in saved)
        return Reply(f":white_check_mark: Saved {len(saved)}:\n{lines}")

    def cancel(self, token: str) -> Reply:
        self.reg.db.delete(f"PENDING#{token}", "-")
        return Reply("Cancelled — nothing saved.")

    # ── read ──────────────────────────────────────────────────────────────────
    def list(self, rest: str) -> Reply:
        want = REL_ALIASES.get(rest.lower()) if rest else None
        if rest and not want:
            return Reply(f"Unknown relationship `{rest}` — use one of {', '.join(RELATIONSHIPS)}.")
        watches = [w for w in self.reg.all() if not want or w.relationship == want]
        if not watches:
            return Reply("Nothing tracked yet — `/inv add NVDA holding 12 @ 118.40`.")
        out = []
        for rel in RELATIONSHIPS:
            group = [w for w in watches if w.relationship == rel]
            if group:
                out.append(f"*{REL_LABEL[rel]}* ({len(group)})")
                out.extend(f"• {watch_line(w).split(' — ', 1)[0]} `{w.id}`" for w in group)
        return Reply("\n".join(out))

    def show(self, rest: str) -> Reply:
        w = self.reg.find(rest) if rest else None
        if not w:
            return Reply(f"No watch matches `{rest}` — see `/inv list`.")
        rows = [f"*{w.label()}*  `{w.id}`", f"Relationship: {REL_LABEL[w.relationship]}"]
        if w.cik:
            rows.append(f"SEC CIK: {w.cik}")
        if w.domain:
            rows.append(f"Website: {w.domain}")
        if w.position:
            rows.append(f"Position: {shares(w.position['shares'])} sh @ {money(w.position.get('cost_basis'))}")
        if w.thesis:
            rows.append(f"Thesis: _{w.thesis}_")
        if w.triggers:
            rows.append("Triggers: " + ", ".join(f"{k} {v}" for k, v in w.triggers.items()))
        for label, attr in (("Aliases", "aliases"), ("Competitors", "competitors"), ("Exclude", "exclude_terms")):
            if getattr(w, attr):
                rows.append(f"{label}: {', '.join(getattr(w, attr))}")
        sched = cadence.describe(cadence.resolve(w.effective_cadence))
        rows.append(f"Digest: {sched} → #{w.effective_channel}")
        return Reply("\n".join(rows))

    def status(self, _rest: str = "") -> Reply:
        ws = self.reg.all()
        counts = ", ".join(f"{sum(w.relationship == r for w in ws)} {REL_LABEL[r].lower()}" for r in RELATIONSHIPS)
        from invbot import budget

        try:
            spend = f"\nModel spend: {budget.guard().describe()}"
        except Exception:  # noqa: BLE001 — status still answers without DynamoDB (tests, local)
            spend = ""
        return Reply(f"Tracking {len(ws)} companies ({counts}).{spend}")

    def sources(self, _rest: str = "") -> Reply:
        if not self.health:
            return Reply("Source checks aren't available here.")
        return Reply(self.health())

    # ── write ─────────────────────────────────────────────────────────────────
    def remove(self, rest: str) -> Reply:
        w = self.reg.find(rest) if rest else None
        if not w:
            return Reply(f"No watch matches `{rest}`.")
        self.reg.remove(w.id)
        return Reply(f"Removed *{w.label()}*. `/inv add` brings it back (thesis and settings are not kept).")

    def position(self, rest: str) -> Reply:
        ref, _, val = rest.partition(" ")
        w = self.reg.find(ref) if ref else None
        if not w:
            return Reply("Usage: `/inv position NVDA 12 @ 118.40` (or `none` to clear).")
        val = val.strip()
        if val.lower() in ("none", "clear", "0", "sold"):
            w.position = None
            self.reg.save(w)
            return Reply(f"Cleared the position on *{w.label()}* (still {REL_LABEL[w.relationship].lower()}; "
                         f"`/inv set {w.id} relationship watch` if you sold out).")
        m = POSITION_RE.fullmatch(val)
        if not m:
            return Reply("Write it as `12 @ 118.40` (shares @ cost basis per share).")
        w.position = {"shares": float(m.group(1).replace(",", "")), "cost_basis": float(m.group(2).replace(",", ""))}
        note = ""
        if w.relationship != "holding":
            w.relationship = "holding"
            note = " (relationship → holding)"
        self.reg.save(w)
        return Reply(f"Updated: {watch_line(w)}{note}")

    def set(self, rest: str) -> Reply:
        parts = rest.split(maxsplit=2)
        if len(parts) < 3:
            return Reply(SET_HELP)
        ref, field, value = parts[0], parts[1].lower(), parts[2].strip()
        w = self.reg.find(ref)
        if not w:
            return Reply(f"No watch matches `{ref}`.")
        try:
            msg = self._apply(w, field, value)
        except ValueError as e:
            return Reply(f":warning: {e}\n\n{SET_HELP}")
        self.reg.save(w)
        return Reply(f"*{w.label()}*: {msg}")

    def _apply(self, w: Watch, field: str, value: str) -> str:
        if field in ("relationship", "rel"):
            rel = REL_ALIASES.get(value.lower())
            if not rel:
                raise ValueError(f"unknown relationship `{value}`")
            w.relationship = rel
            return f"relationship → {REL_LABEL[rel]}"
        if field == "thesis":
            w.thesis = None if value.lower() in ("none", "clear") else value
            return "thesis cleared" if w.thesis is None else "thesis saved"
        if field in TRIGGERS:
            if value.lower() in ("off", "none", "clear"):
                w.triggers.pop(field, None)
                return f"{field} cleared"
            num = float(value.strip("$%").replace(",", ""))
            w.triggers[field] = num
            return f"{field} → {num:g}{'%' if field == 'move_pct' else ''}"
        if field == "cadence":
            if value.lower() == "default":
                w.cadence = None
            else:
                try:
                    w.cadence = cadence.normalize(value)
                except cadence.CadenceError as e:
                    raise ValueError(str(e)) from None
            return f"digest {cadence.describe(cadence.resolve(w.effective_cadence))}"
        if field == "channel":
            w.channel = None if value.lower() == "default" else value.lstrip("#")
            return f"posts to #{w.effective_channel}"
        if field in ("domain", "website", "site"):
            w.domain = re.sub(r"^(https?://)?(www\.)?", "", value.lower()).split("/")[0]
            return f"website → {w.domain}"
        if field == "name":
            w.name = value
            return "renamed"
        if field in LIST_FIELDS:
            attr = LIST_FIELDS[field]
            vals = [] if value.lower() in ("none", "clear") else [v.strip() for v in value.split(",") if v.strip()]
            setattr(w, attr, vals)
            return f"{attr.replace('_', ' ')} → {', '.join(vals) or '(none)'}"
        raise ValueError(f"unknown field `{field}`")


def confirm_blocks(cands: list[Candidate], token: str | None) -> list[dict]:
    lines = []
    for c in cands:
        if c.ok:
            lines.append(f"• {watch_line(c.watch)}" + "".join(f"\n      _{n}_" for n in c.notes))
        else:
            lines.append(f"• :x: `{c.raw}` — {'; '.join(c.errors)}")
    blocks: list[dict] = [{"type": "section", "text": {"type": "mrkdwn", "text": "\n".join(lines)[:2900]}}]
    if token:
        blocks.append({"type": "actions", "elements": [
            {"type": "button", "style": "primary", "text": {"type": "plain_text", "text": "Save"},
             "action_id": "intake_save", "value": token},
            {"type": "button", "text": {"type": "plain_text", "text": "Cancel"},
             "action_id": "intake_cancel", "value": token},
        ]})
    else:
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": "Nothing to save — fix the "
                                                         "lines above and run `/inv add` again."}]})
    return blocks


SET_HELP = """`/inv set <company> <field> <value>`
• `relationship holding|watch|private|interest`
• `thesis Why I own it; what would make me sell`
• `buy_below 95` · `trim_above 220` · `stop_below 80` · `move_pct 7`  (`off` clears)
• `cadence daily|weekdays|weekly|M/W/F 7am|default`
• `domain example.com` · `name New Name` · `channel #somewhere|default`
• `aliases A, B` · `competitors X, Y` · `exclude word, other`  (`none` clears)"""

HELP = f"""*Investment bot* — `/inv <command>`
• `add <lines>` — e.g. `NVDA holding 12 @ 118.40`, `AMD watch`, `"Scale AI" private scale.com`, `nvda, amd`
• `list [holding|watch|private|interest]` · `show <company>` · `remove <company>`
• `position <company> 12 @ 118.40` (or `none`)
• `set …` — see below
• `ask <question>` — e.g. `/inv ask why is NVDA down today?` (or post in #inv-ask, or reply in any bot thread)
• `status` · `sources` (check news/data sources from AWS)
Or just write it: “I bought 15 NVDA at 118.40, watching AMD” — or DM me a positions screenshot.

{SET_HELP}"""
