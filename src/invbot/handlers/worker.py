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



def commands() -> Commands:
    from invbot.intake import extract, route

    store = get_storage()
    return Commands(Registry(), tickers=lambda: sec.ticker_map(store), health=lambda: run_health(post=False),
                    extractor=extract, router=route)


def run_health(post: bool = True) -> str:
    from datetime import UTC, datetime

    results = health.run_checks()
    write_json(get_storage(), "health/sources.json",
               {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "results": results})
    text = health.format_results(results)
    try:                       # ingress routes top-level ask-channel messages by channel id
        from invbot import state
        from invbot.settings import ASK_CHANNEL

        # the state key stays "inv-ask" (internal); Slack keeps a channel's id across renames
        state.put("CHANNEL", "inv-ask", {"id": slack.resolve_channel(ASK_CHANNEL)})
    except Exception as e:  # noqa: BLE001
        log.warning("could not resolve the ask channel: %s", e)
    if post:
        slack.notify_ops(text)
    return text


def handle_slash(msg: dict) -> None:
    from invbot import apphub_usage, models

    models.CALLER.set({"user": msg.get("user_id"), "team": msg.get("team")})
    apphub_usage.event(app="invbot", action="slash_command", slack_user=msg.get("user_id"), slack_team=msg.get("team"))
    text = (msg.get("text") or "").strip()
    if text.lower().startswith("ask "):
        slack.respond(msg["response_url"], ask(text[4:].strip()))
        return
    cmds = commands()
    reply = cmds.exact(text) if text else cmds.run("help")
    if reply is None:
        reply = _natural(cmds, text, [], None)
    if reply is None:
        slack.respond(msg["response_url"], ask(text))
        return
    slack.respond(msg["response_url"], reply.text, reply.blocks)


def _natural(cmds: Commands, text: str, images: list, history: str | None):
    from invbot.models import BudgetStop

    try:
        return cmds.natural(text, images, history)
    except BudgetStop:
        raise
    except Exception as e:  # noqa: BLE001 — a routing failure falls through to the analyst
        log.warning("router failed: %s", e)
        return None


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


def handle_event(ev: dict) -> None:
    if ev.get("type") == "reaction_added":
        jobs.record_reaction(ev)
        return
    from invbot import feedback_log

    if feedback_log.handle(ev):                   # "@inv log this bug …" → App Hub feedback, no model
        return
    from invbot import apphub_usage, models

    models.CALLER.set({"user": ev.get("user"), "team": ev.get("team")})
    apphub_usage.event(app="invbot", action="slack_message", slack_user=ev.get("user"), slack_team=ev.get("team"))
    text = re.sub(r"<@[A-Z0-9]+>", "", ev.get("text") or "").strip()
    if text.lower().startswith("/inv"):
        text = text[4:].strip()
    thread = ev.get("thread_ts") or ev.get("ts")
    cmds = commands()
    channel = ev["channel"]
    slack.mark_thread(channel, thread)            # follow-ups in this thread don't need an @mention
    if not text and not ev.get("files"):
        reply = cmds.run("help")
    else:
        reply = cmds.exact(text) if text else None
    if reply is not None:                         # well-formed command: no model call
        slack.post(channel, reply.text, thread_ts=thread, blocks=reply.blocks)
        return

    # Plain language: the router decides change (confirm card) / read / question (analyst).
    placeholder = slack.post(channel, "_on it…_", thread_ts=thread)
    images, notes = slack.download_images(ev.get("files"))
    history = None
    if ev.get("thread_ts"):
        try:
            history = slack.thread_history(channel, ev["thread_ts"], exclude_ts=ev.get("ts"))
        except Exception as e:  # noqa: BLE001
            log.warning("thread history failed: %s", e)
    suffix = ("\n" + "\n".join(f"_({n})_" for n in notes)) if notes else ""
    from invbot.models import BudgetStop

    try:
        reply = _natural(cmds, text, images, history)
    except BudgetStop:
        slack.update(channel, placeholder["ts"], ":moneybag: I've hit today's model spend limit — exact "
                     "commands (`list`, `add NVDA holding`, …) still work.")
        return
    if reply is not None:
        blocks = reply.blocks
        if blocks and notes:
            blocks = [*blocks, {"type": "context", "elements": [{"type": "mrkdwn", "text": suffix.strip()}]}]
        slack.update(channel, placeholder["ts"], reply.text + suffix, blocks=blocks)
        return
    answer = ask(text or "(screenshot attached)", history)
    slack.update(channel, placeholder["ts"], answer + suffix)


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
