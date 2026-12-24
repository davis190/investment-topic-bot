"""Minimal Slack Web API client (bot token from SSM)."""

from __future__ import annotations

import functools
import logging

import httpx

from invbot.secrets import get_secret
from invbot.settings import CHANNEL_PREFIX

log = logging.getLogger(__name__)
_http = httpx.Client(base_url="https://slack.com/api", timeout=15)


class SlackError(RuntimeError):
    pass


def call(method: str, **payload) -> dict:
    token = get_secret("slack/bot_token")
    resp = _http.post(f"/{method}", json=payload, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise SlackError(f"{method}: {data.get('error')}")
    return data


def _get(method: str, **params) -> dict:
    token = get_secret("slack/bot_token")
    resp = _http.get(f"/{method}", params=params, headers={"Authorization": f"Bearer {token}"})
    resp.raise_for_status()
    data = resp.json()
    if not data.get("ok"):
        raise SlackError(f"{method}: {data.get('error')}")
    return data


@functools.cache
def channel_ids() -> dict[str, str]:
    """name -> id for channels the bot can see (cached per container)."""
    out, cursor = {}, None
    while True:
        params = {"types": "public_channel,private_channel", "limit": 500, "exclude_archived": "true"}
        if cursor:
            params["cursor"] = cursor
        data = _get("conversations.list", **params)
        out.update({c["name"]: c["id"] for c in data.get("channels", [])})
        cursor = (data.get("response_metadata") or {}).get("next_cursor")
        if not cursor:
            return out


def channel_name_for(channel_id: str) -> str | None:
    return next((n for n, i in channel_ids().items() if i == channel_id), None)


def resolve_channel(name_or_id: str) -> str:
    name = name_or_id.lstrip("#")
    if name[:1] in ("C", "G", "D") and name.isupper() and name.isalnum():
        return name
    ids = channel_ids()
    # until a channel is renamed to the prefixed name, fall back to its old unprefixed one
    cid = ids.get(name) or ids.get(name.removeprefix(CHANNEL_PREFIX))
    if not cid:
        raise SlackError(f"channel #{name} not found (create it and /invite the bot)")
    return cid


def post(channel: str, text: str, *, thread_ts: str | None = None, blocks: list | None = None) -> dict:
    payload = {"channel": resolve_channel(channel), "text": text, "unfurl_links": False}
    if thread_ts:
        payload["thread_ts"] = thread_ts
    if blocks:
        payload["blocks"] = blocks
    data = call("chat.postMessage", **payload)
    if not thread_ts:          # replies under the bot's own posts are conversations with the bot
        mark_thread(data["channel"], data["ts"])
    return data


def mark_thread(channel: str, ts: str) -> None:
    try:
        from invbot import state

        state.put(f"BOTTHREAD#{channel}#{ts}", "-", {"at": ts}, ttl_seconds=30 * 86400)
    except Exception:
        log.exception("could not record bot thread")


def thread_history(channel: str, thread_ts: str, exclude_ts: str | None = None, limit: int = 20) -> str:
    """Earlier messages in a thread as 'bot:'/'user:' lines (newest last, trimmed)."""
    data = _get("conversations.replies", channel=channel, ts=thread_ts, limit=limit)
    lines = []
    for m in data.get("messages", []):
        if m.get("ts") == exclude_ts:
            continue
        who = "bot" if m.get("bot_id") else "user"
        lines.append(f"{who}: {(m.get('text') or '').strip()[:1500]}")
    return "\n".join(lines)[-6000:]




IMAGE_FORMATS = {"image/png": "png", "image/jpeg": "jpeg", "image/jpg": "jpeg", "image/gif": "gif",
                 "image/webp": "webp"}
MAX_IMAGE_BYTES = 3_750_000     # Bedrock per-image limit
MAX_IMAGES = 4


def download_images(files: list[dict] | None) -> tuple[list[dict], list[str]]:
    """Slack file objects → [{"format", "bytes"}] for images; plus notes for anything skipped."""
    images, notes = [], []
    if not files:
        return images, notes
    token = get_secret("slack/bot_token")
    for f in files:
        fmt = IMAGE_FORMATS.get(f.get("mimetype", ""))
        name = f.get("name") or f.get("id")
        if not fmt:
            notes.append(f"skipped {name}: only images (png/jpeg/gif/webp) can be read")
        elif len(images) >= MAX_IMAGES:
            notes.append(f"skipped {name}: at most {MAX_IMAGES} images per message")
        elif (f.get("size") or 0) > MAX_IMAGE_BYTES:
            notes.append(f"skipped {name}: larger than 3.75 MB")
        else:
            url = f.get("url_private_download") or f.get("url_private")
            resp = httpx.get(url, headers={"Authorization": f"Bearer {token}"}, follow_redirects=True, timeout=30)
            if resp.status_code != 200 or not resp.headers.get("content-type", "").startswith("image/"):
                notes.append(f"couldn't download {name} (the app needs the files:read scope)")
                continue
            images.append({"format": fmt, "bytes": resp.content})
    return images, notes


def update(channel: str, ts: str, text: str, *, blocks: list | None = None) -> dict:
    payload = {"channel": resolve_channel(channel), "ts": ts, "text": text}
    if blocks:
        payload["blocks"] = blocks
    return call("chat.update", **payload)


def respond(response_url: str, text: str, blocks: list | None = None, *, replace: bool = False) -> None:
    """Reply through a slash-command / interaction response_url (ephemeral to the person who ran it)."""
    body = {"response_type": "ephemeral", "text": text, "replace_original": replace}
    if blocks:
        body["blocks"] = blocks
    httpx.post(response_url, json=body, timeout=10).raise_for_status()


def notify_ops(text: str) -> None:
    """Best-effort post to the ops channel (#inv-ops by default); never raises."""
    from invbot.settings import get_settings

    try:
        post(get_settings().ops_channel, text)
    except Exception:
        log.exception("could not post to the ops channel")

