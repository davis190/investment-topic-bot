# ruff: noqa  — vendored from davis190/app-hub clients/python/apphub_feedback.py (linted there); keep in sync
"""Log a bug or idea to this account's App Hub feedback store. Vendor this file into an app (copy it; boto3 only).

    from apphub_feedback import log, slack_context

    # Slack: "@bot log this …" — the thread if there is one, else just the message
    ctx, files = slack_context(bot_token, channel, ts=event["ts"], thread_ts=event.get("thread_ts"))
    fid = log(app="healthagent", text="the lipid chart is blank", source="slack",
              reporter={"slack": user_id, "slack_team": team_id}, context=ctx, files=files)

    # Web: the signed-in user's form
    fid = log(app="recipeagent", text=body["text"], source="web", reporter={"email": email},
              context={"page": body.get("page")}, files=[("screenshot.png", png_bytes, "image/png")])

Where things live (created in every app account by App Hub's StackSet; no setup per app):
  DynamoDB  apphub-feedback               pk = app id, sk = item id (FB-XXXXXX)
  S3        apphub-feedback-<account>     <app>/<id>/<n>-<file name>
  SSM       /apphub/feedback_table, /apphub/feedback_bucket (the same names, for anyone looking)
The app's role needs dynamodb:PutItem on the table and s3:PutObject on the bucket. Set APPHUB_FEEDBACK_BUCKET to
apphub-feedback-${AWS::AccountId} in the template (or let this file ask STS once).

Item:
  {pk: app, sk: id, id, app, text, status: open|done|wontfix, source: slack|web|hub,
   reporter: {email?|slack?, slack_team?, name?}, context: {page?, channel?, thread_ts?, messages?: [{user, bot?,
   text, ts, files?: [key]}]}, files: [{key, name, type, size}], created_at, updated_at, note?}

Unlike usage reporting, log() raises on failure: the person is waiting for "Logged FB-…" and should hear otherwise.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import urllib.request
from datetime import UTC, datetime
from typing import Any

TABLE = os.environ.get("APPHUB_FEEDBACK_TABLE", "apphub-feedback")
MAX_TEXT = 4000            # per message / item text
MAX_MESSAGES = 60          # per thread
MAX_FILES = 10
MAX_FILE_BYTES = 10_000_000
ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # no 0/O/1/I
_clients: dict[str, Any] = {}


def _client(name: str):
    if name not in _clients:
        import boto3

        _clients[name] = boto3.client(name, region_name=os.environ.get("AWS_REGION", "us-east-1"))
    return _clients[name]


def bucket() -> str:
    name = os.environ.get("APPHUB_FEEDBACK_BUCKET")
    if not name:
        name = f"apphub-feedback-{_client('sts').get_caller_identity()['Account']}"
        os.environ["APPHUB_FEEDBACK_BUCKET"] = name
    return name


def new_id() -> str:
    return "FB-" + "".join(secrets.choice(ALPHABET) for _ in range(6))


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name or "file")[-80:] or "file"


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def log(*, app: str, text: str, source: str, reporter: dict | None = None, context: dict | None = None,
        files: list[tuple[str, bytes, str]] | None = None) -> str:
    """Store one item (and its files). Returns its id, e.g. "FB-7KQ2MX"."""
    if source not in ("slack", "web", "hub"):
        raise ValueError("source must be slack, web or hub")
    text = (text or "").strip()[:MAX_TEXT]
    if not text and not (context or {}).get("messages"):
        raise ValueError("nothing to log")
    fid = new_id()
    stored = []
    for n, (name, body, ctype) in enumerate((files or [])[:MAX_FILES], 1):
        if not body or len(body) > MAX_FILE_BYTES:
            continue
        key = f"{app}/{fid}/{n}-{_safe(name)}"
        _client("s3").put_object(Bucket=bucket(), Key=key, Body=body, ContentType=ctype or "application/octet-stream")
        stored.append({"key": key, "name": name, "type": ctype, "size": len(body)})
    now = _now()
    item = {"pk": app, "sk": fid, "id": fid, "app": app, "text": text, "status": "open", "source": source,
            "reporter": reporter or {}, "context": context or {}, "files": stored, "created_at": now, "updated_at": now}
    _client("dynamodb").put_item(TableName=TABLE, Item=_ddb(item), ConditionExpression="attribute_not_exists(pk)")
    return fid


def _ddb(v: Any) -> dict:
    """Plain JSON → DynamoDB attribute values (no boto3.resource, so the file stays dependency-light)."""
    from boto3.dynamodb.types import TypeSerializer

    ser = TypeSerializer()
    clean = json.loads(json.dumps(v), parse_int=int, parse_float=str)   # floats as strings: Decimal-safe
    return {k: ser.serialize(x) for k, x in clean.items()}


# ── Slack ────────────────────────────────────────────────────────────────────

_KIND = r"(?:bug|issue|problem|feature(?:\s+(?:request|enhancement|idea))?|enhancement|idea|feedback)s?\b"
_LEAD = r"^\s*(?:<@[A-Z0-9]+>\s*)*(?:please\s+|pls\s+)?log\s+(?:(?:this|a|an|the|that|new|as|my)\b\s*)*"
TRIGGER = re.compile(_LEAD + _KIND + r"[\s:,.-]*", re.IGNORECASE)


def is_log_request(text: str) -> bool:
    """"@bot log this bug …", "@bot log a feature enhancement: …", "@bot log as feedback". A feedback word must follow
    "log" — "@bot log this" / "log my lunch" stay ordinary requests (apps where "log" means something else)."""
    return bool(TRIGGER.match(text or ""))


def request_text(text: str) -> str:
    """What the person asked to log, without the mention and the "log this bug" words."""
    return TRIGGER.sub("", text or "", count=1).strip()


def _slack(token: str, method: str, **params) -> dict:
    url = f"https://slack.com/api/{method}?" + "&".join(f"{k}={urllib.request.quote(str(v))}" for k, v in params.items())
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=10) as r:   # noqa: S310
        out = json.loads(r.read())
    if not out.get("ok"):
        raise RuntimeError(f"slack {method}: {out.get('error')}")
    return out


def _download(token: str, url: str) -> bytes | None:
    if not url.startswith("https://files.slack.com/"):
        return None
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})  # noqa: S310 — files.slack.com only
    with urllib.request.urlopen(req, timeout=20) as r:   # noqa: S310
        body = r.read(MAX_FILE_BYTES + 1)
    return body if len(body) <= MAX_FILE_BYTES else None


def slack_context(token: str | None, channel: str, ts: str, thread_ts: str | None = None,
                  messages: list[dict] | None = None, download=None) -> tuple[dict, list[tuple[str, bytes, str]]]:
    """The thread (if `thread_ts`) or the one message, with their files. Needs channels:history (groups:history for
    private channels, im:history for DMs) and files:read. Pass `messages` to skip the API read (a bot that already has
    them) and `download(file) -> bytes` to use the bot's own Slack client for files."""
    if messages is None:
        if thread_ts:
            messages, cursor = [], None
            while len(messages) < MAX_MESSAGES:
                page = _slack(token, "conversations.replies", channel=channel, ts=thread_ts, limit=100,
                              **({"cursor": cursor} if cursor else {}))
                messages += page.get("messages", [])
                cursor = (page.get("response_metadata") or {}).get("next_cursor")
                if not cursor:
                    break
        else:
            page = _slack(token, "conversations.history", channel=channel, latest=ts, inclusive="true", limit=1)
            messages = page.get("messages", [])[:1]
    out, files = [], []
    for m in messages[:MAX_MESSAGES]:
        names = []
        for f in m.get("files") or []:
            if len(files) >= MAX_FILES:
                break
            try:
                body = download(f) if download else _download(token or "", f.get("url_private_download") or f.get("url_private") or "")
            except Exception:  # noqa: S112 — a file we can't fetch is just left out
                continue
            if body:
                files.append((f.get("name") or "file", body, f.get("mimetype") or "application/octet-stream"))
                names.append(f.get("name") or "file")
        out.append({"user": m.get("user") or m.get("bot_id") or "", **({"bot": True} if m.get("bot_id") else {}),
                    "text": (m.get("text") or "")[:MAX_TEXT], "ts": m.get("ts"), **({"files": names} if names else {})})
    ctx = {"channel": channel, "ts": ts, **({"thread_ts": thread_ts} if thread_ts else {}), "messages": out}
    return ctx, files


# ── web ──────────────────────────────────────────────────────────────────────

MAX_SCREENSHOT = 4_000_000


def web_submit(*, app: str, body: dict, email: str | None) -> str:
    """The footer form (FeedbackLink.tsx): {text, page?, screenshot?: "data:image/png;base64,…", name?}. The caller is
    the verified sign-in, never a request field."""
    import base64

    text = str(body.get("text") or "").strip()
    if not text:
        raise ValueError("Say what the bug or idea is.")
    files = []
    shot = body.get("screenshot")
    if isinstance(shot, str) and shot.startswith("data:image/"):
        head, _, data = shot.partition(",")
        ctype = head[5:].split(";")[0]
        if ctype not in ("image/png", "image/jpeg", "image/webp", "image/gif"):
            raise ValueError("Screenshots can be PNG, JPEG, WebP or GIF.")
        raw = base64.b64decode(data, validate=False)
        if len(raw) > MAX_SCREENSHOT:
            raise ValueError("That screenshot is too big (4 MB at most).")
        files.append((_safe(str(body.get("name") or "screenshot")), raw, ctype))
    page = str(body.get("page") or "")[:300] or None
    agent = str(body.get("agent") or "")[:200] or None
    return log(app=app, text=text, source="web", reporter={"email": email} if email else {},
               context={k: v for k, v in {"page": page, "browser": agent}.items() if v}, files=files)
