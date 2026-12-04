"""Minimal Slack Web API client (bot token from SSM)."""

from __future__ import annotations

import functools
import logging

import httpx

from invbot.secrets import get_secret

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
    cid = channel_ids().get(name)
    if not cid:
        raise SlackError(f"channel #{name} not found (create it and /invite the bot)")
    return cid


def post(channel: str, text: str, *, thread_ts: str | None = None, blocks: list | None = None) -> dict:
    payload = {"channel": resolve_channel(channel), "text": text, "unfurl_links": False}
    if thread_ts:
        payload["thread_ts"] = thread_ts
    if blocks:
        payload["blocks"] = blocks
    return call("chat.postMessage", **payload)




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
        log.exception("could not post to #inv-ops")

