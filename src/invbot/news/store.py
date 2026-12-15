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

STORY_DAYS = 14                 # a story stays "known" this long after its last mention
ALERT_MEMORY_DAYS = 4           # recent alerts (any company) shown to triage, to catch cross-company echoes
ALERT_GATE_DAYS = 10            # the pre-send check compares against this company's alerts this far back
SEEN_DAYS = 10                  # > private_lookback_days, so the window never re-admits a seen story
ITEM_FIELDS = ("watch_id", "source", "title", "url", "published", "kind", "about", "subject", "event",
               "materiality", "direction", "summary", "importance", "collected", "story", "repeat")


def load_seen(store: Storage, watch_id: str) -> dict:
    return read_json(store, f"news/seen/{watch_id}.json") or {"ids": {}, "titles": []}


def save_seen(store: Storage, watch_id: str, seen: dict, now: datetime) -> None:
    cutoff = (now - timedelta(days=SEEN_DAYS)).isoformat()
    seen["ids"] = {k: v for k, v in seen["ids"].items() if v >= cutoff}
    seen["titles"] = [t for t in seen["titles"] if t[0] >= cutoff][-400:]
    story_cut = (now - timedelta(days=STORY_DAYS)).isoformat()
    seen["stories"] = sorted((s for s in seen.get("stories", []) if s["last"] >= story_cut),
                             key=lambda s: s["last"], reverse=True)[:60]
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


def update_stories(seen: dict, items: list[Item], now: datetime) -> None:
    """New stories get an entry; repeats and new developments bump it (so long-running stories stay known)."""
    stories = {s["id"]: s for s in seen.setdefault("stories", [])}
    for it in items:
        if not it.story or it.about == "unrelated" or (it.materiality < 1 and not it.repeat):
            continue
        s = stories.get(it.story)
        if s is None:
            s = stories[it.story] = {"id": it.story, "summary": it.summary or it.title, "first": it.published,
                                     "last": now.isoformat(), "mentions": 0}
            seen["stories"].append(s)
        s["mentions"] += 1
        s["last"] = now.isoformat()
        if not it.repeat and it.summary and it.story != it.id:     # new development: latest facts lead
            s["summary"] = it.summary


def known_stories(seen: dict, watch_id: str, now: datetime) -> list[dict]:
    """This company's recent stories + other companies' recent alerts, keyed K1.. for the triage prompt."""
    out = [{"story": s["id"], "summary": s["summary"], "first": s["first"]}
           for s in seen.get("stories", [])[:40]]
    for a in recent_alerts(now):
        if a.get("watch_id") != watch_id and a.get("story") not in {o["story"] for o in out}:
            out.append({"story": a["story"], "summary": a["summary"], "first": a.get("published", ""),
                        "watch": f"alerted for {a.get('label', a.get('watch_id'))}"})
    for n, k in enumerate(out, 1):
        k["key"] = f"K{n}"
    return out


def record_alert(watch_id: str, label: str, item: dict) -> None:
    from invbot import state

    state.put("ALERTED", f"{datetime.now(UTC).isoformat()}#{item['id']}",
              {"watch_id": watch_id, "label": label, "story": item.get("story") or item["id"],
               "summary": item.get("summary") or item.get("title", ""), "published": item.get("published", "")},
              ttl_seconds=ALERT_GATE_DAYS * 86400)


def recent_alerts(now: datetime, *, days: int = ALERT_MEMORY_DAYS, watch_id: str | None = None,
                  limit: int = 25) -> list[dict]:
    from invbot import state

    try:
        rows = state.query("ALERTED")
    except Exception:  # noqa: BLE001 — no table locally/tests: no cross-company memory
        return []
    cut = (now - timedelta(days=days)).isoformat()
    rows = [r for r in rows if r.get("sk", "") >= cut and (watch_id is None or r.get("watch_id") == watch_id)]
    return sorted(rows, key=lambda r: r.get("sk", ""), reverse=True)[:limit]


def queue_alert(item: dict) -> None:
    from invbot import state

    state.put("ALERTQ", f"{datetime.now(UTC).isoformat()}#{item['id']}", item, ttl_seconds=2 * 86400)


def take_queued_alerts() -> list[dict]:
    from invbot import state

    rows = state.query("ALERTQ")
    for r in rows:
        state.delete("ALERTQ", r["sk"])
    return rows
