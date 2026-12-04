"""Deterministic price signals: user triggers + position math. Agents explain these; they never compute them."""

from __future__ import annotations

from invbot.settings import load_config
from invbot.watches.model import Watch


def move_threshold(w: Watch) -> float | None:
    if "move_pct" in w.triggers:
        return w.triggers["move_pct"]
    return load_config("alerts")["default_move_pct"].get(w.relationship)


def triggers_hit(w: Watch, price: float, day_pct: float | None) -> list[tuple[str, str]]:
    """[(trigger_name, message)] for every trigger the price crosses."""
    t, hits = w.triggers, []
    if t.get("buy_below") is not None and price <= t["buy_below"]:
        hits.append(("buy_below", f"at ${price:,.2f}, at or below your buy level ${t['buy_below']:,.2f}"))
    if t.get("trim_above") is not None and price >= t["trim_above"]:
        hits.append(("trim_above", f"at ${price:,.2f}, at or above your trim level ${t['trim_above']:,.2f}"))
    if t.get("stop_below") is not None and price <= t["stop_below"]:
        hits.append(("stop_below", f"at ${price:,.2f}, at or below your stop ${t['stop_below']:,.2f}"))
    mv = move_threshold(w)
    if mv is not None and day_pct is not None and abs(day_pct) >= mv:
        hits.append((f"move_{'up' if day_pct > 0 else 'down'}", f"{day_pct:+.1f}% today (your alert: ±{mv:g}%)"))
    return hits


def position_summary(w: Watch, price: float) -> dict | None:
    p = w.position
    if not p or not p.get("shares"):
        return None
    value = p["shares"] * price
    out = {"shares": p["shares"], "value": round(value, 2)}
    if p.get("cost_basis"):
        cost = p["shares"] * p["cost_basis"]
        out.update({"cost": round(cost, 2), "pl": round(value - cost, 2), "pl_pct": round((value / cost - 1) * 100, 2)})
    return out


def price_line(w: Watch, latest: dict) -> str:
    """'$137.91 −8.4% · 10 sh, P/L +$179 (+14.9%) · 30% off 52w high'"""
    if not latest:
        return ""
    bits = [f"${latest['price']:,.2f} {latest['day_pct']:+.1f}%"]
    pos = position_summary(w, latest["price"])
    if pos and "pl" in pos:
        sign = "+" if pos["pl"] >= 0 else "−"
        bits.append(f"P/L {sign}${abs(pos['pl']):,.0f} ({pos['pl_pct']:+.1f}%)")
    s = latest.get("stats") or {}
    if s.get("from_high_pct") is not None and s["from_high_pct"] <= -15:
        bits.append(f"{abs(s['from_high_pct']):.0f}% off 52w high")
    for name, label in (("buy_below", "buy ≤"), ("trim_above", "trim ≥"), ("stop_below", "stop ≤")):
        if w.triggers.get(name) is not None:
            bits.append(f"{label} ${w.triggers[name]:,.2f}")
    return " · ".join(bits)
