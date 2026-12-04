"""EventBridge Scheduler (every 15 min) → decide which jobs are due. Pure logic in `due_jobs`.

The schedule isn't clock-aligned, so every timed job uses a 15-minute window + a dedupe key.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from invbot.settings import load_config

log = logging.getLogger()
log.setLevel(logging.INFO)
CT = ZoneInfo("America/Chicago")
WINDOW = timedelta(minutes=15)


def _hm(s: str) -> time:
    h, m = map(int, s.split(":"))
    return time(h, m)


def in_window(now_ct: datetime, at: str) -> bool:
    start = datetime.combine(now_ct.date(), _hm(at), tzinfo=CT)
    return start <= now_ct < start + WINDOW


def due_jobs(now: datetime, health_checked: bool, digest_slots: set[str] = frozenset()) -> list[dict]:
    sched, news, alerts = load_config("schedule"), load_config("news"), load_config("alerts")
    now_ct = now.astimezone(CT)
    day = now_ct.date().isoformat()
    weekday = now_ct.weekday() < 5
    jobs = []

    if now_ct.hour == sched["ticker_refresh_hour_ct"]:
        jobs.append({"job": "ticker_refresh", "dedupe": f"JOB#tickers#{day}"})
    if now_ct.hour == sched["source_health_hour_ct"] or not health_checked:
        jobs.append({"job": "source_health", "dedupe": f"JOB#health#{day}"})

    c = news["collect"]
    daytime = weekday and 6 <= now_ct.hour < 22
    every = c["every_hours_day"] if daytime else c["every_hours_off"]
    jobs.append({"job": "collect", "dedupe": f"JOB#collect#{day}#{'d' if daytime else 'o'}{now_ct.hour // every}"})

    start_h = news["importance"]["alert_hours_ct"][0]
    if now_ct.hour == start_h:
        jobs.append({"job": "alert_flush", "dedupe": f"JOB#alertflush#{day}"})

    open_, close = (_hm(x) for x in alerts["market_hours_ct"])
    if weekday and open_ <= now_ct.time() <= close:
        jobs.append({"job": "quotes", "dedupe": f"JOB#quotes#{day}#{now_ct.hour}{now_ct.minute // 30}"})
    if weekday and in_window(now_ct, alerts["close_snapshot_ct"]):
        jobs.append({"job": "close_snapshot", "dedupe": f"JOB#close#{day}"})

    for slot in sorted(digest_slots):
        if in_window(now_ct, slot):
            jobs.append({"job": "digest", "slot": slot, "day": day, "dedupe": f"JOB#digest#{day}#{slot}"})
    return jobs


def handler(_event, _context):
    import boto3

    from invbot import state
    from invbot.settings import get_settings
    from invbot.storage import get_storage
    from invbot.watches import cadence
    from invbot.watches.registry import Registry

    health_checked = get_storage().modified_at("health/sources.json") is not None
    slots = {cadence.resolve(w.effective_cadence)["time"] for w in Registry().all()}
    sqs = boto3.client("sqs")
    dispatched = []
    for job in due_jobs(datetime.now(UTC), health_checked, slots):
        if not state.claim_once(job["dedupe"], ttl_seconds=8 * 86400):
            continue
        sqs.send_message(QueueUrl=get_settings().agent_queue_url, MessageBody=json.dumps({"kind": "job", **job}))
        dispatched.append(job["job"])
    log.info("dispatched %s", dispatched)
    return {"dispatched": dispatched}
