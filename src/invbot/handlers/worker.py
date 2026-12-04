"""SQS → do the work: slash commands, button clicks, DMs/@mentions, reactions, scheduled jobs."""

from __future__ import annotations

import json
import logging
import re

from invbot import jobs
from invbot.commands import Commands
from invbot.slack import api as slack
from invbot.sources import health, sec
from invbot.storage import get_storage, write_json
from invbot.watches.registry import Registry

log = logging.getLogger()
log.setLevel(logging.INFO)

ADD_HINT = re.compile(r"^(add|track|follow|watch|i (just )?(bought|own|sold|hold|invested|added|picked up))\b|"
                      r"\b(\d[\d,.]* shares?|@ ?\$?\d)", re.IGNORECASE)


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
    try:                       # ingress routes top-level #inv-ask messages by channel id
        from invbot import state

        state.put("CHANNEL", "inv-ask", {"id": slack.resolve_channel("inv-ask")})
    except Exception as e:  # noqa: BLE001
        log.warning("could not resolve #inv-ask: %s", e)
    if post:
        slack.notify_ops(text)
    return text


def handle_slash(msg: dict) -> None:
    text = (msg.get("text") or "").strip()
    if text.lower().startswith("ask "):
        slack.respond(msg["response_url"], ask(text[4:].strip()))
        return
    reply = commands().run(text)
    slack.respond(msg["response_url"], reply.text, reply.blocks)


def ask(question: str, history: str | None = None) -> str:
    """Run the analyst; record spend. Returns Slack text."""
    from datetime import UTC, datetime

    from invbot import agent, budget, state

    g = budget.guard()
    if g.mode == budget.HARD_STOP:
        return f":moneybag: I've hit the spend limit ({g.describe()}), so I'm not answering questions right now."
    store = get_storage()
    ctx = agent.Ctx(registry=Registry(), store=store, tickers=lambda: sec.ticker_map(store))
    try:
        result = agent.answer(ctx, question, history=history)
    except Exception as e:
        log.exception("agent failed")
        slack.notify_ops(f":rotating_light: Q&A failed: `{e}`")
        return f"Sorry — something broke: `{e}`"
    budget.add(result["cost_usd"])
    now = datetime.now(UTC)
    state.put(f"USAGE#{now.date().isoformat()}", f"{now.isoformat()}#ask",
              {"question": question[:500], "cost_usd": result["cost_usd"], "tools": result["tools"],
               "ungrounded": result["ungrounded"], "model": result["model"]}, ttl_seconds=400 * 86400)
    return result["text"]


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
    channel = ev["channel"]
    slack.mark_thread(channel, thread)            # follow-ups in this thread don't need an @mention
    if first in COMMAND_WORDS:
        reply = cmds.run(text)
    elif not text and not ev.get("files"):
        reply = cmds.run("help")
    else:
        reply = None
        images, notes = slack.download_images(ev.get("files"))
        if images or ADD_HINT.search(text):           # looks like a list update → intake model first
            reply = cmds.free_text(text, images)
        if reply is None:
            placeholder = slack.post(channel, "_looking into it…_", thread_ts=thread)
            history = None
            if ev.get("thread_ts"):
                try:
                    history = slack.thread_history(channel, ev["thread_ts"], exclude_ts=ev.get("ts"))
                except Exception as e:  # noqa: BLE001
                    log.warning("thread history failed: %s", e)
            answer = ask(text or "(screenshot attached)", history)
            if notes:
                answer += "\n" + "\n".join(f"_({n})_" for n in notes)
            slack.update(channel, placeholder["ts"], answer)
            return
        if notes:
            reply.text += "\n" + "\n".join(f"_({n})_" for n in notes)
    slack.post(channel, reply.text, thread_ts=thread, blocks=reply.blocks)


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
