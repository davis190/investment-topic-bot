"""DynamoDB single-table state.

  pk                      sk            use
  WATCH                   {watch_id}    watch registry (companies now, topics in Phase 2)
  PENDING#{token}         -             intake rows waiting for ✅ Save (TTL 1 day)
  SLACKEVT#{event_id}     -             dedupe Slack deliveries (TTL 1 day)
  JOB#...                 -             dispatcher dedupe (TTL 8 days)
  BOTTHREAD#{channel}#{ts} -            threads the bot is in (Phase 1)
"""

from __future__ import annotations

import functools
import time
from decimal import Decimal

import boto3

from invbot.settings import get_settings


@functools.cache
def table():
    return boto3.resource("dynamodb").Table(get_settings().state_table)


def to_ddb(obj):
    """floats → Decimal, drop None (DynamoDB rejects floats)."""
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, dict):
        return {k: to_ddb(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [to_ddb(v) for v in obj]
    return obj


def from_ddb(obj):
    if isinstance(obj, Decimal):
        return int(obj) if obj == obj.to_integral_value() else float(obj)
    if isinstance(obj, dict):
        return {k: from_ddb(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [from_ddb(v) for v in obj]
    return obj


def claim_once(key: str, ttl_seconds: int = 86400) -> bool:
    """Atomically mark `key` as seen. True the first time, False on repeats."""
    try:
        table().put_item(Item={"pk": key, "sk": "-", "ttl": int(time.time()) + ttl_seconds},
                         ConditionExpression="attribute_not_exists(pk)")
        return True
    except table().meta.client.exceptions.ConditionalCheckFailedException:
        return False


def put(pk: str, sk: str, item: dict, ttl_seconds: int | None = None) -> None:
    row = {**to_ddb(item), "pk": pk, "sk": sk}
    if ttl_seconds:
        row["ttl"] = int(time.time()) + ttl_seconds
    table().put_item(Item=row)


def get(pk: str, sk: str) -> dict | None:
    item = table().get_item(Key={"pk": pk, "sk": sk}).get("Item")
    return None if item is None else from_ddb({k: v for k, v in item.items() if k not in ("pk", "sk", "ttl")})


def delete(pk: str, sk: str) -> None:
    table().delete_item(Key={"pk": pk, "sk": sk})


def query(pk: str) -> list[dict]:
    from boto3.dynamodb.conditions import Key

    out, kwargs = [], {"KeyConditionExpression": Key("pk").eq(pk)}
    while True:
        resp = table().query(**kwargs)
        out.extend(from_ddb({k: v for k, v in i.items() if k not in ("pk", "ttl")}) for i in resp["Items"])
        if "LastEvaluatedKey" not in resp:
            return out
        kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
