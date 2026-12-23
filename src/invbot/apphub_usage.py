"""Report model calls and app activity to App Hub (vendored from davis190/app-hub clients/python; keep in sync). Vendor this file into an app (copy it; only needs boto3).

    from apphub_usage import report, tokens_from, event

    resp = bedrock.converse(modelId=MODEL, ...)
    report(app="healthagent", model=MODEL, tokens=tokens_from(resp),
           slack_user=user_id, slack_team=team_id, agent="assistant", feature="meal_photo",
           latency_ms=elapsed_ms)

    event(app="bettracker", action="bet_create", email=user_email)     # an interaction worth counting
    event(app="healthagent", action="slack_message", slack_user=user_id, slack_team=team_id)

What is sent: app, who (an email or a Slack user/team id), agent/feature/action names, model id, token counts,
ok, latency. Never prompts, responses or any other content. Sign-ins come from apphub_signin.py (Cognito trigger).

It never raises and never blocks for long: 2-second timeouts, no retries, and any error is logged at debug
level and dropped — reporting must not break the app. Turn it off with APPHUB_USAGE=off.

Setup per app:
  * IAM: `events:PutEvents` on arn:aws:events:us-east-1:*:event-bus/apphub-usage, and `ssm:GetParameter` on this
    account's parameter /apphub/usage_bus (App Hub's StackSet creates it; holds the bus ARN, read once per container).
    Or set APPHUB_USAGE_BUS to the ARN and skip the SSM read.
  * The app's account must be the one listed for it in App Hub's apps.yaml (events from other accounts are dropped).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

log = logging.getLogger("apphub_usage")
BUS = os.environ.get("APPHUB_USAGE_BUS", "")
_client = None
_bus_read = False


def _config():
    from botocore.config import Config

    return Config(connect_timeout=2, read_timeout=2, retries={"max_attempts": 1})


def _bus() -> str:
    """The bus ARN: APPHUB_USAGE_BUS, else SSM APPHUB_USAGE_BUS_PARAM (default /apphub/usage_bus), read once."""
    global BUS, _bus_read
    if BUS or _bus_read:
        return BUS
    _bus_read = True
    try:
        import boto3

        name = os.environ.get("APPHUB_USAGE_BUS_PARAM", "/apphub/usage_bus")
        BUS = boto3.client("ssm", config=_config()).get_parameter(Name=name)["Parameter"]["Value"]
    except Exception as e:  # noqa: BLE001 — no bus → no reporting; never break the app
        log.debug("apphub usage bus unreadable: %s", type(e).__name__)
    return BUS


def _events():
    global _client
    if _client is None:
        import boto3

        _client = boto3.client("events", region_name="us-east-1", config=_config())
    return _client


def _who(email: str | None, slack_user: str | None, slack_team: str | None) -> dict[str, str]:
    if email:
        return {"email": email}
    if slack_user:
        return {"slack": slack_user, **({"slack_team": slack_team} if slack_team else {})}
    return {}


def _put(detail_type: str, detail: dict) -> None:
    if os.environ.get("APPHUB_USAGE", "").lower() == "off" or not _bus():
        return
    try:
        r = _events().put_events(Entries=[{"Source": "apphub.usage", "DetailType": detail_type,
                                           "Detail": json.dumps(detail), "EventBusName": _bus()}])
        if r.get("FailedEntryCount"):
            log.debug("apphub usage event not accepted: %s", r["Entries"][0].get("ErrorCode"))
    except Exception as e:  # noqa: BLE001 — never let reporting break the app
        log.debug("apphub usage event failed: %s", type(e).__name__)


def _get(obj: Any, *names: str) -> int:
    for n in names:
        v = obj.get(n) if isinstance(obj, dict) else getattr(obj, n, None)
        if v is not None:
            try:
                return int(v)
            except (TypeError, ValueError):
                return 0
    return 0


def tokens_from(result: Any) -> dict[str, int]:
    """Token counts from a Bedrock Converse response, a Strands AgentResult, or an Anthropic SDK message."""
    usage: Any = None
    if isinstance(result, dict):
        usage = result.get("usage")                                  # bedrock-runtime converse()
    if usage is None and getattr(result, "metrics", None) is not None:
        usage = getattr(result.metrics, "accumulated_usage", None)   # strands AgentResult
    if usage is None:
        usage = getattr(result, "usage", None)                       # anthropic Message
    if usage is None:
        return {}
    return {
        "input": _get(usage, "inputTokens", "input_tokens"),
        "output": _get(usage, "outputTokens", "output_tokens"),
        "cache_read": _get(usage, "cacheReadInputTokens", "cacheReadInputTokenCount", "cache_read_input_tokens"),
        "cache_write": _get(usage, "cacheWriteInputTokens", "cacheWriteInputTokenCount", "cache_creation_input_tokens"),
    }


def report(*, app: str, model: str, tokens: dict[str, int] | None = None, email: str | None = None,
           slack_user: str | None = None, slack_team: str | None = None, agent: str | None = None,
           feature: str | None = None, ok: bool = True, latency_ms: int | None = None) -> None:
    """One model call."""
    _put("llm.call", {"v": 1, "app": app, "user": _who(email, slack_user, slack_team), "agent": agent,
                      "feature": feature, "model": model, "tokens": tokens or {}, "ok": ok, "latency_ms": latency_ms})


def event(*, app: str, action: str, email: str | None = None, slack_user: str | None = None,
          slack_team: str | None = None) -> None:
    """One interaction: action is snake_case (login, slack_message, bet_create …)."""
    _put("app.event", {"v": 1, "app": app, "user": _who(email, slack_user, slack_team), "action": action})
