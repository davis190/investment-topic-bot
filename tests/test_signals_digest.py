from datetime import datetime
from zoneinfo import ZoneInfo

from invbot import digest
from invbot.jobs import due_watches
from invbot.signals import position_summary, price_line, triggers_hit
from invbot.sources.prices import stats
from invbot.watches.model import Watch

W = Watch(id="nvda", name="NVIDIA Corp", ticker="NVDA", relationship="holding",
          position={"shares": 10, "cost_basis": 120.0}, triggers={"trim_above": 200.0, "stop_below": 100.0})


def test_triggers():
    assert [n for n, _ in triggers_hit(W, 99.0, -1.0)] == ["stop_below"]
    assert [n for n, _ in triggers_hit(W, 150.0, -8.4)] == ["move_down"]      # default holding move 7%
    assert triggers_hit(W, 150.0, 2.0) == []
    w = Watch(id="amd", name="AMD", ticker="AMD", relationship="buy_watch", triggers={"buy_below": 120.0, "move_pct": 3})
    assert [n for n, _ in triggers_hit(w, 119.0, 3.5)] == ["buy_below", "move_up"]


def test_position_and_price_line():
    assert position_summary(W, 150.0) == {"shares": 10, "value": 1500.0, "cost": 1200.0, "pl": 300.0, "pl_pct": 25.0}
    line = price_line(W, {"price": 150.0, "day_pct": -8.4, "stats": {"from_high_pct": -30.2}})
    assert line == "$150.00 -8.4% · P/L +$300 (+25.0%) · 30% off 52w high · trim ≥ $200.00 · stop ≤ $100.00"


def test_stats():
    bars = [(f"d{i}", 100.0 + i) for i in range(260)]
    s = stats(bars)
    assert s["close"] == 359 and s["day_pct"] == round((359 / 358 - 1) * 100, 2)
    assert s["high_52w"] == 359 and s["from_high_pct"] == 0 and s["ma50"] == sum(range(310, 360)) / 50


def test_digest_formatting():
    items = [
        {"id": "1", "summary": "Minor thing", "importance": 33, "direction": "neutral", "url": "u1", "source": "A",
         "published": "2026-12-04T10:00"},
        {"id": "2", "summary": "Guidance cut", "importance": 100, "materiality": 3, "direction": "hurts", "url": "u2",
         "source": "Reuters", "published": "2026-12-04T09:00"},
    ]
    other = Watch(id="amd", name="AMD", ticker="AMD", relationship="buy_watch")
    latest = {"price": 150.0, "day_pct": -8.4, "stats": {}}
    when = datetime(2026, 12, 4, 9, 0, tzinfo=ZoneInfo("America/Chicago"))
    text = digest.overview("portfolio", when, [(other, [], {"price": 1.0, "day_pct": 0.5}), (W, items, latest)])
    assert text.splitlines()[0] == "*Portfolio — Fri Dec 4*"
    assert ":red_circle: *NVIDIA Corp (NVDA)*  $150.00 -8.4%" in text and "Guidance cut (+1)" in text
    assert "_Quiet: AMD (AMD) ($1.00 +0.5%)_" in text
    detail = digest.watch_detail(W, items, latest).splitlines()
    assert detail[1] == ":red_circle: *Guidance cut* — <u2|Reuters>"
    assert digest.watch_detail(other, [], {}).endswith("_No material news._")


def test_blocks_split():
    blocks = digest.blocks_for("\n".join("x" * 100 for _ in range(80)))
    assert len(blocks) == 3 and all(len(b["text"]["text"]) <= 3000 for b in blocks)


def test_due_watches():
    ws = [W, Watch(id="i", name="I", relationship="interest"), Watch(id="t", name="T", cadence="mon/wed/fri 07:00")]
    assert [w.id for w in due_watches(ws, "fri", "09:00")] == ["nvda"]
    assert [w.id for w in due_watches(ws, "sat", "09:00")] == ["i"]
    assert [w.id for w in due_watches(ws, "wed", "07:00")] == ["t"]
