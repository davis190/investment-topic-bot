"""SQS → do the work: slash commands, button clicks, DMs/@mentions, reactions, scheduled jobs."""

from __future__ import annotations

import json
import logging
import re

from invbot import jobs
from invbot.commands import Commands, Reply
from invbot.slack import api as slack
from invbot.sources import health, sec
from invbot.storage import get_storage, write_json
from invbot.watches.registry import Registry

log = logging.getLogger()
log.setLevel(logging.INFO)

NOT_YET = ("I can add or update companies from a message or a positions screenshot. Questions about news "
           "are coming next — for now try `/inv show <company>` or `/inv help`.")


def commands() -> Commands:
    from invbot.intake import extract

    store = get_storage()
    return Commands(Registry(), tickers=lambda: sec.ticker_map(store), health=lambda: run_health(post=False),
                    extractor=extract)


def run_health(post: bool = True) -> str:
    from datetime import UTC, datetime

    results = health.run_checks()
    write_json(get_storage(), "health/sources.json",
               {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "results": results})
    text = health.format_results(results)
    if post:
        slack.notify_ops(text)
    return text


def handle_slash(msg: dict) -> None:
    reply = commands().run(msg.get("text", ""))
    slack.respond(msg["response_url"], reply.text, reply.blocks)


def handle_interaction(payload: dict) -> None:
    if payload.get("type") != "block_actions":
        return
    action = (payload.get("actions") or [{}])[0]
    cmds = commands()
    if action.get("action_id") == "intake_save":
        reply = cmds.confirm(action["value"])
    elif action.get("action_id") == "intake_cancel":
        reply = cmds.cancel(action["value"])
    else:
        log.info("ignoring action %s", action.get("action_id"))
        return
    if payload.get("response_url"):
        slack.respond(payload["response_url"], reply.text, reply.blocks, replace=True)
    else:
        ch, ts = payload["container"]["channel_id"], payload["container"]["message_ts"]
        slack.update(ch, ts, reply.text, blocks=reply.blocks or [
            {"type": "section", "text": {"type": "mrkdwn", "text": reply.text}}])


COMMAND_WORDS = {"help", "add", "list", "ls", "show", "remove", "rm", "set", "position", "pos", "status", "sources"}


def handle_event(ev: dict) -> None:
    if ev.get("type") == "reaction_added":
        jobs.record_reaction(ev)
        return
    text = re.sub(r"<@[A-Z0-9]+>", "", ev.get("text") or "").strip()
    if text.lower().startswith("/inv"):
        text = text[4:].strip()
    thread = ev.get("thread_ts") or ev.get("ts")
    cmds = commands()
    first = text.split(maxsplit=1)[0].lower() if text else ""
    if first in COMMAND_WORDS:
        reply = cmds.run(text)
    elif not text and not ev.get("files"):
        reply = cmds.run("help")
    else:
        images, notes = slack.download_images(ev.get("files"))
        reply = cmds.free_text(text, images) or Reply(NOT_YET)
        if notes:
            reply.text += "\n" + "\n".join(f"_({n})_" for n in notes)
    slack.post(ev["channel"], reply.text, thread_ts=thread, blocks=reply.blocks)


JOBS = {"source_health": lambda _m: run_health(post=True),
        "ticker_refresh": lambda _m: sec.refresh_ticker_map(get_storage()),
        **jobs.JOBS}


def handler(event, _context):
    for record in event.get("Records", []):
        msg = json.loads(record["body"])
        kind = msg.get("kind")
        try:
            if kind == "slash":
                handle_slash(msg)
            elif kind == "interaction":
                handle_interaction(msg["payload"])
            elif kind == "slack_event":
                handle_event(msg["event"])
            elif kind == "job":
                JOBS[msg["job"]](msg)
            else:
                log.info("ignoring message kind=%s", kind)
        except Exception as e:
            log.exception("worker failed on %s", kind)
            slack.notify_ops(f":rotating_light: worker failed on `{kind}/{msg.get('job', '')}`: `{e}`")
            raise
