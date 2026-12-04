"""EventBridge Scheduler (every 15 min) → decide which jobs are due. Pure logic in `due_jobs`."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from invbot.settings import load_config

log = logging.getLogger()
log.setLevel(logging.INFO)
CT = ZoneInfo("America/Chicago")


def due_jobs(now: datetime, health_checked: bool) -> list[dict]:
    cfg = load_config("schedule")
    now_ct = now.astimezone(CT)
    day = now_ct.date().isoformat()
    jobs = []
    if now_ct.hour == cfg["ticker_refresh_hour_ct"]:
        jobs.append({"job": "ticker_refresh", "dedupe": f"JOB#tickers#{day}"})
    if now_ct.hour == cfg["source_health_hour_ct"] or not health_checked:
        jobs.append({"job": "source_health", "dedupe": f"JOB#health#{day}"})
    return jobs


def handler(_event, _context):
    import boto3

    from invbot import state
    from invbot.settings import get_settings
    from invbot.storage import get_storage

    health_checked = get_storage().modified_at("health/sources.json") is not None
    sqs = boto3.client("sqs")
    dispatched = []
    for job in due_jobs(datetime.now(UTC), health_checked):
        if not state.claim_once(job["dedupe"], ttl_seconds=8 * 86400):
            continue
        sqs.send_message(QueueUrl=get_settings().agent_queue_url, MessageBody=json.dumps({"kind": "job", **job}))
        dispatched.append(job["job"])
    log.info("dispatched %s", dispatched)
    return {"dispatched": dispatched}
