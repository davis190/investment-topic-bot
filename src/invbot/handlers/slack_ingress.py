"""API Gateway → Lambda: Slack Events API, slash commands, and button clicks.

Slack needs a 2xx within 3 s, so this only verifies, dedupes, and enqueues; `worker` does the work.
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.parse

import boto3

from invbot import state
from invbot.secrets import get_secret
from invbot.settings import get_settings
from invbot.slack.verify import verify_signature

log = logging.getLogger()
log.setLevel(logging.INFO)
_sqs = boto3.client("sqs")

HANDLED_EVENTS = {"app_mention", "message", "reaction_added"}
ALLOWED_SUBTYPES = {None, "file_share"}


def _resp(status: int, body: dict | str = "") -> dict:
    if isinstance(body, dict):
        return {"statusCode": status, "headers": {"Content-Type": "application/json"}, "body": json.dumps(body)}
    return {"statusCode": status, "body": body}


def _enqueue(msg: dict) -> None:
    _sqs.send_message(QueueUrl=get_settings().agent_queue_url, MessageBody=json.dumps(msg))


def should_handle(event: dict) -> bool:
    """Phase 0: @mentions anywhere and DMs. (Un-tagged thread replies arrive with chat in Phase 1.)"""
    if event.get("type") not in HANDLED_EVENTS:
        return False
    if event.get("bot_id") or event.get("subtype") not in ALLOWED_SUBTYPES:
        return False
    if event["type"] == "reaction_added":
        return True
    if event["type"] == "message":
        return event.get("channel_type") == "im"
    return True


def handler(event, _context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()

    if not verify_signature(get_secret("slack/signing_secret"), headers.get("x-slack-request-timestamp"),
                            body, headers.get("x-slack-signature")):
        log.warning("bad slack signature")
        return _resp(401, "invalid signature")

    if headers.get("x-slack-retry-num"):
        return _resp(200)

    if headers.get("content-type", "").startswith("application/json"):
        payload = json.loads(body)
        if payload.get("type") == "url_verification":
            return _resp(200, {"challenge": payload["challenge"]})
        if payload.get("type") == "event_callback":
            ev = payload.get("event", {})
            if should_handle(ev) and state.claim_once(f"SLACKEVT#{payload.get('event_id')}"):
                _enqueue({"kind": "slack_event", "event": ev})
        return _resp(200)

    form = dict(urllib.parse.parse_qsl(body))
    if "command" in form:
        _enqueue({"kind": "slash", "text": form.get("text", ""), "channel_id": form.get("channel_id"),
                  "user_id": form.get("user_id"), "response_url": form.get("response_url")})
        return _resp(200)
    if "payload" in form:
        _enqueue({"kind": "interaction", "payload": json.loads(form["payload"])})
        return _resp(200)
    return _resp(400, "unsupported request")
