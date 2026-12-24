"""Scheduled jobs (run by the worker). Slack I/O goes through `slack` so tests can swap it."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from invbot import budget, digest, state
from invbot.news import store as news_store
from invbot.settings import ALERTS_CHANNEL, get_settings, load_config
from invbot.slack import api as slack
from invbot.sources import prices
from invbot.storage import get_storage
from invbot.watches import cadence
from invbot.watches.model import Watch
from invbot.watches.registry import Registry

log = logging.getLogger(__name__)
CT = ZoneInfo("America/Chicago")
ALERTS = ALERTS_CHANNEL
DAY_NAMES = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _enqueue(msg: dict) -> None:
    import boto3

    boto3.client("sqs").send_message(QueueUrl=get_settings().agent_queue_url, MessageBody=json.dumps(msg))


def _latest(w: Watch) -> dict:
    return prices.latest(get_storage(), w.ticker) if w.ticker else {}


def in_alert_hours(now: datetime) -> bool:
    start, end = load_config("news")["importance"]["alert_hours_ct"]
    return start <= now.astimezone(CT).hour < end


# ── news ──────────────────────────────────────────────────────────────────────

def collect(_msg: dict) -> None:
    """Fan out: one SQS message per watch keeps each run well inside the Lambda timeout."""
    for w in Registry().all():
        _enqueue({"kind": "job", "job": "collect_watch", "watch_id": w.id})


def collect_watch(msg: dict) -> None:
    from invbot.news.collect import collect_watch as run

    w = Registry().get(msg["watch_id"])
    if not w:
        return
    result = run(w, get_storage())
    items = result["items"]
    if items:
        news_store.put_items(items)
    if result["meta"].get("backfill"):        # first 30 days of history → digest only, never alerts
        items = []
    threshold = load_config("news")["importance"]["alert_min_importance"]
    for it in items:                          # repeats never reach here (collect drops them)
        if it.importance >= threshold and state.claim_once(f"ALERT#{it.id}", 7 * 86400):
            send_alert(w, it.to_dict())
    if result["meta"].get("budget_stop") and state.claim_once(f"BUDGETSTOP#{datetime.now(UTC).date()}"):
        slack.notify_ops(f":moneybag: Spend limit reached — triage paused: {result['meta']['budget_stop']}")
    elif budget.guard().mode == budget.WARN and state.claim_once(f"BUDGETWARN#{datetime.now(UTC).date()}"):
        slack.notify_ops(f":moneybag: Model spend is above the daily warning level: {budget.guard().describe()}")


def send_alert(w: Watch, item: dict, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    if not in_alert_hours(now):
        news_store.queue_alert({**item, "watch_id": w.id})
        return
    from invbot.news import triage

    story = item.get("story") or item["id"]
    if not state.claim_once(f"ALERTSTORY#{story}", 10 * 86400):
        return            # one alert per story, ever: later developments go to the digest
    recent = news_store.recent_alerts(now, days=news_store.ALERT_GATE_DAYS, watch_id=w.id, limit=20)
    match = triage.already_alerted(w, item, recent)
    if match is not None:
        log.info("alert for %s suppressed — same as recent alert #%s: %s", w.id, match, item.get("summary"))
        return
    news_store.record_alert(w.id, w.label(), item)
    resp = slack.post(ALERTS, digest.alert_text(w, item, _latest(w)))
    state.put(f"FEEDMSG#{resp['channel']}#{resp['ts']}", "-", {"watch_id": w.id, "item_ids": [item["id"]]},
              ttl_seconds=60 * 86400)


def alert_flush(_msg: dict) -> None:
    reg = Registry()
    for row in news_store.take_queued_alerts():
        w = reg.get(row["watch_id"])
        if w:
            send_alert(w, row)


# ── prices ────────────────────────────────────────────────────────────────────

def _public(statuses: tuple[str, ...] | None = None) -> list[Watch]:
    return [w for w in Registry().all() if w.ticker and (statuses is None or w.relationship in statuses)]


def quotes(_msg: dict) -> None:
    from invbot.signals import triggers_hit

    store, day = get_storage(), datetime.now(CT).date().isoformat()
    for w in _public(("holding", "buy_watch")):
        try:
            data = prices.record_quote(store, w.ticker)
        except Exception as e:  # noqa: BLE001 — one bad quote never blocks the rest
            log.warning("quote %s failed: %s", w.ticker, e)
            continue
        q = data["quote"]
        for name, message in triggers_hit(w, q["price"], q["day_pct"]):
            if state.claim_once(f"TRIG#{w.id}#{name}#{day}", 3 * 86400):
                slack.post(ALERTS, digest.trigger_text(w, message, prices.latest(store, w.ticker)))


def close_snapshot(_msg: dict) -> None:
    store, failed = get_storage(), []
    for w in _public():
        try:
            prices.snapshot_close(store, w.ticker)
        except Exception as e:  # noqa: BLE001
            log.warning("close snapshot %s failed: %s", w.ticker, e)
            failed.append(w.ticker)
    if failed:
        slack.notify_ops(f":warning: Close snapshot failed for {', '.join(failed)} (Yahoo chart)")


# ── digests ───────────────────────────────────────────────────────────────────

def due_watches(watches: list[Watch], weekday: str, slot: str) -> list[Watch]:
    return [w for w in watches if cadence.is_due(w.effective_cadence, weekday, slot)]


def _since(w: Watch, now: datetime) -> datetime:
    last = state.get("DIGESTED", w.id)
    if last:
        return datetime.fromisoformat(last["at"])
    return now - timedelta(days=7)        # first digest: covers the backfill whenever it ran


def run_digest(msg: dict, now: datetime | None = None) -> None:
    now = now or datetime.now(UTC)
    weekday = DAY_NAMES[datetime.fromisoformat(msg["day"]).weekday()]
    due = due_watches(Registry().all(), weekday, msg["slot"])
    store = get_storage()
    by_channel: dict[str, list[tuple[Watch, list[dict], dict]]] = {}
    for w in due:
        if w.ticker and w.relationship in ("holding", "buy_watch"):
            try:
                prices.record_quote(store, w.ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("digest quote %s failed: %s", w.ticker, e)
        items = news_store.items_since(w.id, _since(w, now))
        by_channel.setdefault(w.effective_channel, []).append((w, items, _latest(w)))
    for channel, entries in by_channel.items():
        post_digest(channel, entries, now)
        for w, _items, _l in entries:
            state.put("DIGESTED", w.id, {"at": now.isoformat()})


def post_digest(channel: str, entries: list[tuple[Watch, list[dict], dict]], now: datetime) -> None:
    if not any(items or (w.ticker and w.relationship == "holding") for w, items, _l in entries):
        log.info("digest %s: nothing new, not posting", channel)       # private names are quiet for weeks
        return
    text = digest.overview(channel, now.astimezone(CT), entries)
    top = slack.post(channel, text, blocks=digest.blocks_for(text))
    for w, items, latest in entries:
        if not items and not (w.ticker and w.relationship == "holding"):
            continue
        detail = digest.watch_detail(w, items, latest)
        resp = slack.post(channel, detail, thread_ts=top["ts"], blocks=digest.blocks_for(detail))
        state.put(f"FEEDMSG#{resp['channel']}#{resp['ts']}", "-",
                  {"watch_id": w.id, "item_ids": [i["id"] for i in items]}, ttl_seconds=60 * 86400)


# ── feedback ──────────────────────────────────────────────────────────────────

def record_reaction(ev: dict) -> None:
    item = ev.get("item") or {}
    ref = state.get(f"FEEDMSG#{item.get('channel')}#{item.get('ts')}", "-")
    if not ref:
        return
    state.put("FEEDBACK", f"{datetime.now(UTC).isoformat()}#{ev.get('user')}",
              {"reaction": ev.get("reaction"), "channel": item.get("channel"), "ts": item.get("ts"), **ref})


JOBS = {"collect": collect, "collect_watch": collect_watch, "alert_flush": alert_flush, "quotes": quotes,
        "close_snapshot": close_snapshot, "digest": run_digest}
