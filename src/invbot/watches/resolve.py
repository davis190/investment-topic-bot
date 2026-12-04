"""Parsed rows → Watch candidates, filling ticker/CIK/name from the SEC ticker map."""

from __future__ import annotations

from dataclasses import dataclass, field

from invbot.sources.sec import lookup
from invbot.watches.model import Watch, slugify
from invbot.watches.parse import Row


@dataclass
class Candidate:
    watch: Watch | None
    raw: str
    notes: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.watch is not None and not self.errors


def _title(name: str) -> str:
    """SEC titles are SHOUTING ('NVIDIA CORP') — soften for display."""
    if not name.isupper():
        return name
    keep = {"AI", "AMD", "IBM", "ASML", "NVIDIA", "TSMC", "SA", "NV", "PLC", "AG", "SE", "II", "III"}
    return " ".join(w if w in keep else w.capitalize() for w in name.split())


def _norm(name: str) -> str:
    from invbot.news.fetch import short_name

    return short_name(name).lower().replace(",", "").strip()


def name_match(tmap: dict[str, dict], name: str) -> dict | None:
    """SEC-listed company whose short name equals `name` (e.g. 'Anthropic' → 'Anthropic, PBC')."""
    target = _norm(name)
    if len(target) < 4:
        return None
    return next((v for v in tmap.values() if _norm(v["name"]) == target), None)


def resolve_row(row: Row, tmap: dict[str, dict], existing_ids: set[str]) -> Candidate:
    cand = Candidate(watch=None, raw=row.raw, errors=list(row.errors))
    if cand.errors:
        return cand
    rel = row.relationship or "interest"
    tick = row.ticker_candidate
    hit = lookup(tmap, tick) if tick and rel != "private" else None
    if hit:
        w = Watch(id=slugify(hit["ticker"]), name=_title(hit["name"]), ticker=hit["ticker"], cik=hit["cik"],
                  relationship=rel, domain=row.domain)
    else:
        name = row.identifier.strip('"')
        if tick and rel != "private" and name.isupper():
            cand.notes.append(f"`{tick}` isn't an SEC-listed ticker — saved as a name-only company")
        w = Watch(id=slugify(name), name=name, relationship=rel, domain=row.domain)
        listed = name_match(tmap, name)
        if listed:
            cand.notes.append(f"{_title(listed['name'])} is SEC-listed as `{listed['ticker']}` — add "
                              f"`{listed['ticker']}` instead to get filings and prices")
        if rel == "private" and not row.domain:
            cand.notes.append(f"add the website (`/inv set {w.id} domain example.com`) — it sharpens news "
                              "matching")
    if row.shares is not None:
        w.position = {"shares": row.shares, "cost_basis": row.cost_basis}
    if w.id in existing_ids:
        cand.notes.append("already tracked — saving updates it")
    cand.watch = w
    return cand
