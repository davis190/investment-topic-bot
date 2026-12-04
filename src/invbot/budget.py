"""Spend guard: running daily/monthly model spend in DynamoDB.

  pk SPEND#2026-12-04   sk -   usd (atomic ADD)
  pk SPEND#2026-12      sk -   usd
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from invbot.settings import load_config

NORMAL, WARN, HARD_STOP = "normal", "warn", "hard_stop"


def _keys(now: datetime) -> tuple[str, str]:
    return f"SPEND#{now.date().isoformat()}", f"SPEND#{now.strftime('%Y-%m')}"


def add(usd: float, now: datetime | None = None) -> None:
    from invbot import state

    if not usd:
        return
    now = now or datetime.now(UTC)
    for key, days in zip(_keys(now), (3, 40), strict=True):
        state.table().update_item(
            Key={"pk": key, "sk": "-"}, UpdateExpression="ADD usd :c SET #t = if_not_exists(#t, :ttl)",
            ExpressionAttributeNames={"#t": "ttl"},
            ExpressionAttributeValues={":c": Decimal(str(round(usd, 6))), ":ttl": int(time.time()) + days * 86400})


def totals(now: datetime | None = None) -> tuple[float, float]:
    from invbot import state

    now = now or datetime.now(UTC)
    out = []
    for key in _keys(now):
        item = state.table().get_item(Key={"pk": key, "sk": "-"}).get("Item") or {}
        out.append(float(item.get("usd", 0)))
    return out[0], out[1]


def decide(day_usd: float, month_usd: float) -> str:
    cfg = load_config("budget")
    if day_usd >= cfg["daily_hard_usd"] or month_usd >= cfg["monthly_usd"] * cfg["monthly_hard_fraction"]:
        return HARD_STOP
    if day_usd >= cfg["daily_soft_usd"]:
        return WARN
    return NORMAL


@dataclass
class Guard:
    mode: str
    day_usd: float
    month_usd: float

    def describe(self) -> str:
        cfg = load_config("budget")
        return (f"today ${self.day_usd:.2f} (warn ${cfg['daily_soft_usd']:.2f} / stop ${cfg['daily_hard_usd']:.2f}), "
                f"month ${self.month_usd:.2f} of ${cfg['monthly_usd']:.0f}")


def guard() -> Guard:
    day, month = totals()
    return Guard(decide(day, month), day, month)
