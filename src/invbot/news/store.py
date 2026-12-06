"""Triaged items in DynamoDB; per-watch seen-set + recent titles in S3.

  DynamoDB pk ITEM#{watch_id}  sk {published}#{item_id}   materiality ≥ 1 only (TTL 60 d)
  DynamoDB pk ALERTQ           sk {queued_at}#{item_id}   alerts held overnight (TTL 2 d)
  S3 news/seen/{watch_id}.json  {"ids": {id: iso}, "titles": [[iso, [tokens]]], "feeds": [...], "feeds_checked": iso}
  S3 news/triage/{date}/{watch_id}-{HHMM}.json   every triaged item (materiality 0 too) → eval labels
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

from invbot.news.items import Item
from invbot.settings import load_config
from invbot.storage import Storage, read_json, write_json

SEEN_DAYS = 10                  # > private_lookback_days, so the window never re-admits a seen story
ITEM_FIELDS = ("watch_id", "source", "title", "url", "published", "kind", "about", "subject", "event",
               "materiality", "direction", "summary", "importance", "collected")


def load_seen(store: Storage, watch_id: str) -> dict:
    return read_json(store, f"news/seen/{watch_id}.json") or {"ids": {}, "titles": []}


def save_seen(store: Storage, watch_id: str, seen: dict, now: datetime) -> None:
    cutoff = (now - timedelta(days=SEEN_DAYS)).isoformat()
    seen["ids"] = {k: v for k, v in seen["ids"].items() if v >= cutoff}
    seen["titles"] = [t for t in seen["titles"] if t[0] >= cutoff][-400:]
    write_json(store, f"news/seen/{watch_id}.json", seen)


def log_triage(store: Storage, watch_id: str, items: list[Item], now: datetime) -> None:
    if items:
        write_json(store, f"news/triage/{now.date().isoformat()}/{watch_id}-{now.strftime('%H%M')}.json",
                   [it.to_dict() for it in items])


def put_items(items: list[Item]) -> None:
    from invbot import state

    ttl = load_config("news")["digest"]["item_ttl_days"] * 86400
    with state.table().batch_writer(overwrite_by_pkeys=["pk", "sk"]) as bw:
        for it in items:
            row = {k: getattr(it, k) for k in ITEM_FIELDS if getattr(it, k) not in (None, "")}
            bw.put_item(Item={**row, "pk": f"ITEM#{it.watch_id}", "sk": f"{it.published}#{it.id}", "id": it.id,
                              "ttl": int(time.time()) + ttl})


def items_since(watch_id: str, since: datetime) -> list[dict]:
    """Items *collected* since `since` (a late-indexed or backfilled story counts when we found it).
    The sort key is the publish time, so read back to the oldest a collect can reach, then filter."""
    from boto3.dynamodb.conditions import Key

    from invbot import state

    reach = since - timedelta(days=load_config("news")["collect"]["backfill_days"] + 1)
    out, kwargs = [], {"KeyConditionExpression": Key("pk").eq(f"ITEM#{watch_id}") & Key("sk").gte(reach.isoformat()),
                       "ScanIndexForward": False}
    while True:
        resp = state.table().query(**kwargs)
        out.extend(state.from_ddb(i) for i in resp["Items"])
        if "LastEvaluatedKey" not in resp:
            break
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return [i for i in out if (i.get("collected") or i.get("published", "")) >= since.isoformat()]


def queue_alert(item: dict) -> None:
    from invbot import state

    state.put("ALERTQ", f"{datetime.now(UTC).isoformat()}#{item['id']}", item, ttl_seconds=2 * 86400)


def take_queued_alerts() -> list[dict]:
    from invbot import state

    rows = state.query("ALERTQ")
    for r in rows:
        state.delete("ALERTQ", r["sk"])
    return rows
