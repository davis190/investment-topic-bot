"""Bugs and ideas → App Hub (apphub_feedback.py: this account's apphub-feedback table + bucket, made by App Hub's
StackSet). "@inv log this bug …" / "… log a feature …" in Slack is caught before the agent: in a thread the whole
thread is kept (messages + files), otherwise just that message. Logs carry the item id only.
"""

from __future__ import annotations

import json
import logging

from invbot import apphub_feedback
from invbot.secrets import get_secret
from invbot.slack import api as slack

log = logging.getLogger(__name__)
APP = "invbot"


def handle(ev: dict) -> bool:
    """True if `ev` was a log request (handled here; the agent never sees it)."""
    text = ev.get("text") or ""
    if not apphub_feedback.is_log_request(text):
        return False
    channel, ts, root = ev["channel"], ev["ts"], ev.get("thread_ts")
    in_thread = bool(root) and root != ts
    try:
        try:
            got = slack._get("conversations.replies", channel=channel, ts=root if in_thread else ts, limit=100)
            messages = got.get("messages") or []
            if not in_thread:
                messages = messages[:1]
        except Exception as e:  # noqa: BLE001 — history unreadable: keep at least this message
            log.warning(json.dumps({"event": "feedback_history_failed", "error": type(e).__name__}))
            messages = [{"user": ev.get("user"), "text": text, "ts": ts, "files": ev.get("files") or []}]
        ctx, files = apphub_feedback.slack_context(get_secret("slack/bot_token"), channel, ts=ts,
                                                   thread_ts=root if in_thread else None, messages=messages)
        fid = apphub_feedback.log(app=APP, text=apphub_feedback.request_text(text), source="slack",
                                  reporter={"slack": ev.get("user"), **({"slack_team": ev["team"]} if ev.get("team") else {})},
                                  context=ctx, files=files)
    except Exception:
        log.exception("feedback log failed")
        slack.post(channel, ":warning: I couldn't log that just now — try again in a minute.", thread_ts=root or ts)
        return True
    log.info(json.dumps({"event": "feedback_logged", "id": fid, "messages": len(ctx["messages"]), "files": len(files)}))
    slack.post(channel, f":memo: Logged {'this thread' if in_thread else 'that'} as *{fid}* — it's on the list of bugs "
               "and ideas to work through.", thread_ts=root or ts)
    return True
