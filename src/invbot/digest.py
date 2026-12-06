"""Digest + alert formatting (pure). Overview message in the channel, per-company detail in its thread."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from invbot.settings import load_config
from invbot.signals import price_line
from invbot.watches.model import Watch

ICON = {"helps": ":large_green_circle:", "hurts": ":red_circle:"}
CHANNEL_TITLE = {"portfolio": "Portfolio", "private-investments": "Private investments"}


def link(url: str | None, label: str) -> str:
    label = label.replace("|", "/").replace(">", "").replace("<", "")
    return f"<{url}|{label}>" if url else label


def when_tag(it: dict) -> str:
    """' (Nov 12)' for stories published well before we found them (backfill, late indexing)."""
    try:
        pub = datetime.fromisoformat(it["published"])
        found = datetime.fromisoformat(it.get("collected") or it["published"])
    except (KeyError, TypeError, ValueError):
        return ""
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=UTC)
    if found.tzinfo is None:
        found = found.replace(tzinfo=UTC)
    if found - pub < timedelta(days=load_config("news")["digest"]["show_date_after_days"]):
        return ""
    return f" ({pub.strftime('%b %-d')})"


def item_line(it: dict) -> str:
    icon = ICON.get(it.get("direction"), ":white_circle:")
    text = it.get("summary") or it.get("title", "")
    if it.get("materiality", 0) >= 3:
        text = f"*{text}*"
    comp = f"_{it['subject']}:_ " if it.get("about") == "competitor" and it.get("subject") else ""
    return f"{icon} {comp}{text}{when_tag(it)} — {link(it.get('url'), it.get('source') or 'source')}"


def rank(items: list[dict]) -> list[dict]:
    """Most important first; newest first among equals."""
    newest = sorted(items, key=lambda i: i.get("published", ""), reverse=True)
    return sorted(newest, key=lambda i: -(i.get("importance") or 0))


def watch_detail(w: Watch, items: list[dict], latest: dict) -> str:
    n = load_config("news")["digest"]["max_items_per_watch"]
    head = f"*{w.label()}*"
    pl = price_line(w, latest) if w.ticker else ""
    if pl:
        head += f"  {pl}"
    lines = [head]
    ranked = rank(items)
    lines += [item_line(i) for i in ranked[:n]]
    if len(ranked) > n:
        lines.append(f"_+{len(ranked) - n} smaller items_")
    if not items:
        lines.append("_No material news._")
    return "\n".join(lines)


def overview(channel: str, when: datetime, entries: list[tuple[Watch, list[dict], dict]]) -> str:
    title = CHANNEL_TITLE.get(channel, f"#{channel}")
    lines = [f"*{title} — {when.strftime('%a %b %-d')}*"]
    quiet = []
    for w, items, latest in sorted(entries, key=lambda e: -max([i.get("importance", 0) for i in e[1]] or [0])):
        pl = price_line(w, latest) if w.ticker else ""
        if not items:
            quiet.append(w.label() + (f" ({pl.split(' · ')[0]})" if pl else ""))
            continue
        top = rank(items)[0]
        mark = ICON.get(top.get("direction"), ":white_circle:")
        more = f" (+{len(items) - 1})" if len(items) > 1 else ""
        lines.append(f"{mark} *{w.label()}*{'  ' + pl if pl else ''}\n      {top.get('summary') or top.get('title')}{more}")
    if quiet:
        lines.append(f"_Quiet: {', '.join(quiet)}_")
    lines.append("_Details in the thread. React 👍/👎 on items to tune what I flag._")
    return "\n".join(lines)


def alert_text(w: Watch, it: dict, latest: dict) -> str:
    pl = price_line(w, latest) if w.ticker else ""
    return (f":rotating_light: *{w.label()}* — {it.get('summary') or it.get('title')}\n"
            f"{link(it.get('url'), it.get('source') or 'source')}" + (f" · {pl}" if pl else ""))


def trigger_text(w: Watch, message: str, latest: dict) -> str:
    return f":bell: *{w.label()}* {message}\n{price_line(w, latest)}"


def blocks_for(text: str) -> list[dict]:
    """Split long mrkdwn into ≤3000-char section blocks on line boundaries."""
    blocks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 2900:
            blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": cur}})
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": cur}})
    return blocks[:50]
