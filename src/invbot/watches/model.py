"""Watch = one thing the bot follows: a company now, a topic in Phase 2."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from invbot.settings import PORTFOLIO_CHANNEL, PRIVATE_CHANNEL

RELATIONSHIPS = ("holding", "buy_watch", "private", "interest")
REL_ALIASES = {
    "holding": "holding", "hold": "holding", "own": "holding", "owned": "holding", "held": "holding",
    "buy_watch": "buy_watch", "buywatch": "buy_watch", "watch": "buy_watch", "watching": "buy_watch",
    "buy": "buy_watch", "considering": "buy_watch",
    "private": "private", "investor": "private",
    "interest": "interest", "interested": "interest", "follow": "interest", "following": "interest",
}
REL_LABEL = {"holding": "Holding", "buy_watch": "Watching to buy", "private": "Private investment",
             "interest": "Interested"}
DEFAULT_CADENCE = {"holding": "weekdays", "buy_watch": "weekdays", "private": "weekdays", "interest": "weekly"}
DEFAULT_CHANNEL = {"holding": PORTFOLIO_CHANNEL, "buy_watch": PORTFOLIO_CHANNEL, "private": PRIVATE_CHANNEL,
                   "interest": PORTFOLIO_CHANNEL}
TRIGGERS = ("buy_below", "trim_above", "stop_below", "move_pct")


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "watch"


@dataclass
class Watch:
    id: str
    name: str
    relationship: str = "interest"
    kind: str = "company"
    ticker: str | None = None
    cik: str | None = None
    domain: str | None = None
    aliases: list[str] = field(default_factory=list)
    exclude_terms: list[str] = field(default_factory=list)
    competitors: list[str] = field(default_factory=list)
    thesis: str | None = None
    position: dict | None = None          # {"shares": float, "cost_basis": float}
    triggers: dict = field(default_factory=dict)
    cadence: str | None = None            # None → relationship default
    channel: str | None = None            # None → relationship default
    created_at: str | None = None
    updated_at: str | None = None

    @property
    def effective_cadence(self) -> str:
        return self.cadence or DEFAULT_CADENCE.get(self.relationship, "daily")

    @property
    def effective_channel(self) -> str:
        return self.channel or DEFAULT_CHANNEL.get(self.relationship, PORTFOLIO_CHANNEL)

    @property
    def is_public(self) -> bool:
        return bool(self.ticker)

    def label(self) -> str:
        return f"{self.name} ({self.ticker})" if self.ticker else self.name

    def to_item(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v not in (None, [], {})}

    @classmethod
    def from_item(cls, item: dict) -> Watch:
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in item.items() if k in known})
