"""`/inv` commands (also accepted as DM / @mention text). Pure logic: returns a Reply; handlers do Slack I/O."""

from __future__ import annotations

import copy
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
                 extractor: Callable[..., tuple[str, list[Row]]] | None = None,
                 router: Callable[..., object] | None = None):
        self.reg = registry
        self.tickers = tickers
        self.health = health
        self.extractor = extractor      # intake model: (text, images) -> (intent, rows)
        self.router = router            # intake model: (text, images, watchlist=, history=) -> intake.Route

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

    def exact(self, text: str) -> Reply | None:
        """Run `text` only if it is a well-formed command (so "show me NVDA news" isn't misread as `show`)."""
        sub, _, rest = (text or "").strip().partition(" ")
        sub, rest = sub.lower(), rest.strip()
        ok = False
        if sub in ("help", "status", "sources"):
            ok = not rest
        elif sub in ("list", "ls"):
            ok = not rest or rest.lower() in REL_ALIASES
        elif sub in ("show", "remove", "rm"):
            ok = bool(rest) and self.reg.find(rest) is not None
        elif sub in ("position", "pos"):
            ref, _, val = rest.partition(" ")
            val = val.strip()
            ok = (self.reg.find(ref) is not None if ref else False) and (
                val.lower() in ("none", "clear", "0", "sold") or bool(POSITION_RE.fullmatch(val)))
        elif sub == "set":
            parts = rest.split(maxsplit=2)
            ok = len(parts) == 3 and self.reg.find(parts[0]) is not None
            if ok:
                try:
                    self._apply(copy.deepcopy(self.reg.find(parts[0])), parts[1].lower(), parts[2])
                except ValueError:
                    ok = False
        elif sub == "add":
            ok = bool(rest) and not any(r.errors for r in parse_add(rest))
        return self.run(text) if ok else None

    def natural(self, text: str, images: list[dict] | None = None, history: str | None = None) -> Reply | None:
        """Plain language → change card / read command. None means it's a question for the analyst."""
        if not self.router:
            return None
        wl = [{"id": w.id, "name": w.label(), "relationship": w.relationship, "position": w.position}
              for w in self.reg.all()]
        r = self.router(text, images, watchlist=wl, history=history)
        if r.intent == "read" and r.command:
            sub = r.command.split(maxsplit=1)[0].lower()
            if sub in ("list", "ls", "show", "status", "sources", "help"):
                return self.run(r.command)
            return None
        if r.intent == "change" and (r.rows or r.ops):
            return self.propose(r.rows, r.ops)
        return None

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
        return self.propose(rows, [])

    def propose(self, rows: list[Row], ops: list[dict]) -> Reply:
        """Confirm card for adds and edits. Nothing changes until ✅ Save."""
        tmap = self.tickers()
        existing = {w.id for w in self.reg.all()}
        cands = [resolve_row(r, tmap, existing) for r in rows]
        good = [c for c in cands if c.ok]
        op_lines, good_ops = self.run_ops(ops, save=False, extra=[c.watch for c in good])
        token = _secrets.token_urlsafe(9)
        if good or good_ops:
            self.reg.db.put(f"PENDING#{token}", "-", {"watches": [c.watch.to_item() for c in good],
                                                      "ops": good_ops}, PENDING_TTL)
        if ops and not rows:
            title = f"Make {len(good_ops)} change{'' if len(good_ops) == 1 else 's'}?"
        elif ops:
            title = f"Add {len(good)} and make {len(good_ops)} change{'' if len(good_ops) == 1 else 's'}?"
        else:
            title = f"Add {len(good)} compan{'y' if len(good) == 1 else 'ies'}?"
        return Reply(title, blocks=confirm_blocks(cands, token if (good or good_ops) else None, op_lines))

    def confirm(self, token: str) -> Reply:
        item = self.reg.db.get(f"PENDING#{token}", "-")
        if not item:
            return Reply("That confirmation expired or was already used — ask again.")
        self.reg.db.delete(f"PENDING#{token}", "-")
        saved = [self.reg.save(Watch.from_item(i), merge=True) for i in item.get("watches") or []]
        lines = [f"• {watch_line(w)}" for w in saved]
        if item.get("ops"):
            op_lines, _ = self.run_ops(item["ops"], save=True)
            lines += op_lines
        return Reply(":white_check_mark: Done:\n" + "\n".join(lines))

    # ── edit ops (from plain language) ────────────────────────────────────────
    def run_ops(self, ops: list[dict], *, save: bool, extra: list[Watch] | None = None) -> tuple[list[str], list[dict]]:
        """Apply ops to working copies; save=False is the preview. Returns (card lines, ops that worked)."""
        work: dict[str, Watch | None] = {}
        lines, good = [], []

        def lookup(ref: str) -> Watch | None:
            r = str(ref or "").strip().lstrip("$").lower()
            for w in list(extra or []):
                if r in (w.id, (w.ticker or "").lower(), w.name.lower()):
                    return work.setdefault(w.id, copy.deepcopy(w))
            found = self.reg.find(r) if r else None
            if found is None:
                return None
            return work[found.id] if found.id in work else work.setdefault(found.id, found)

        for op in ops:
            try:
                w = lookup(op.get("company"))
                if w is None:
                    raise ValueError(f"`{op.get('company')}` isn't on your list")
                lines.append("• " + self._op(w, op, work))
                good.append(op)
            except (ValueError, TypeError) as e:
                lines.append(f"• :x: {e}")
        if save:
            for wid, w in work.items():
                if w is None:
                    self.reg.remove(wid)
                else:
                    self.reg.save(w)
        return lines, good

    def _op(self, w: Watch, op: dict, work: dict) -> str:
        kind = op["op"]
        if kind == "remove":
            work[w.id] = None
            return f"Remove *{w.label()}*"
        if kind == "set":
            fld = str(op.get("field") or "").lower()
            return f"*{w.label()}*: " + self._apply(w, fld, str(op.get("value", "")).strip())
        if kind == "position":
            sh, cb = _num(op.get("shares")), _num(op.get("cost_basis"))
            if not sh or sh <= 0:
                raise ValueError(f"no share count for {w.label()}")
            w.position, w.relationship = {"shares": sh, "cost_basis": cb}, "holding"
            return f"*{w.label()}*: position → {shares(sh)} sh @ {money(cb)}"
        if kind == "bought":
            add, price = _num(op.get("shares")), _num(op.get("price"))
            if not add or add <= 0:
                raise ValueError(f"how many {w.label()} shares?")
            old = w.position or {}
            old_sh, old_cb = old.get("shares") or 0, old.get("cost_basis")
            total = old_sh + add
            if not old_sh:
                cb = price
            elif old_cb is not None and price is not None:
                cb = round((old_sh * old_cb + add * price) / total, 4)
            else:
                cb = None
            w.position, w.relationship = {"shares": total, "cost_basis": cb}, "holding"
            was = f"{shares(old_sh)} → " if old_sh else ""
            note = "" if cb is not None else " (cost basis unknown — tell me the price to track P/L)"
            return f"*{w.label()}*: bought {shares(add)} → {was}{shares(total)} sh @ {money(cb)} avg{note}"
        if kind == "sold":
            cut = _num(op.get("shares"))
            old_sh = (w.position or {}).get("shares") or 0
            if cut is None or (old_sh and cut >= old_sh):
                w.position = None
                rel = "" if w.relationship != "holding" else " (still listed as holding — say what it is now)"
                return f"*{w.label()}*: sold all, position cleared{rel}"
            if not old_sh:
                raise ValueError(f"no position recorded for {w.label()} to sell from")
            w.position = {**w.position, "shares": old_sh - cut}
            return f"*{w.label()}*: sold {shares(cut)} → {shares(old_sh - cut)} sh @ {money(w.position.get('cost_basis'))}"
        raise ValueError(f"unknown change `{kind}`")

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
            return Reply("Nothing tracked yet — tell me something like “I own 12 NVDA at 118.40, watching AMD”.")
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
            return Reply(f"No watch matches `{rest}` — ask me what you're tracking.")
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
        return Reply(f"Removed *{w.label()}*. Re-add it any time (thesis and settings are not kept).")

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
                         "tell me what it is now if you sold out).")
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


def _num(x) -> float | None:
    if x is None or x == "":
        return None
    return float(str(x).replace(",", "").strip("$ "))


def confirm_blocks(cands: list[Candidate], token: str | None, op_lines: list[str] | None = None) -> list[dict]:
    lines = []
    for c in cands:
        if c.ok:
            lines.append(f"• {watch_line(c.watch)}" + "".join(f"\n      _{n}_" for n in c.notes))
        else:
            lines.append(f"• :x: `{c.raw}` — {'; '.join(c.errors)}")
    lines += op_lines or []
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
                                                         "lines above and try again."}]})
    return blocks


SET_HELP = """`/inv set <company> <field> <value>`
• `relationship holding|watch|private|interest`
• `thesis Why I own it; what would make me sell`
• `buy_below 95` · `trim_above 220` · `stop_below 80` · `move_pct 7`  (`off` clears)
• `cadence daily|weekdays|weekly|M/W/F 7am|default`
• `domain example.com` · `name New Name` · `channel #somewhere|default`
• `aliases A, B` · `competitors X, Y` · `exclude word, other`  (`none` clears)"""

HELP = f"""*Investment bot* — just @mention me (or DM me) in plain words:
• “I bought 15 NVDA at 118.40 and I'm watching AMD” · a positions screenshot · “we invested in Scale AI (scale.com)”
• “sold 5 NVDA” · “stop following AMD” · “alert me if NVDA drops below 100” · “AMD weekly digest is enough”
• “what am I tracking?” · “why is NVDA down today?”
Changes always come back as a card — nothing is saved until you press *Save*.

Exact commands also work (with `/inv` or after an @mention):
• `add <lines>` — e.g. `NVDA holding 12 @ 118.40`, `AMD watch`, `"Scale AI" private scale.com`, `nvda, amd`
• `list [holding|watch|private|interest]` · `show <company>` · `remove <company>`
• `position <company> 12 @ 118.40` (or `none`)
• `set …` — see below
• `ask <question>` — e.g. `/inv ask why is NVDA down today?` (or post in #inv-ask, or reply in any bot thread)
• `status` · `sources` (check news/data sources from AWS)
Or just write it: “I bought 15 NVDA at 118.40, watching AMD” — or DM me a positions screenshot.

{SET_HELP}"""
