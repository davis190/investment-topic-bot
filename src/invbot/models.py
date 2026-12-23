"""Model roles, single Converse calls, and cost metering. Model IDs come only from config/models.yaml."""

from __future__ import annotations

import contextvars
import functools
import json
import logging
import time

from invbot.settings import load_config

log = logging.getLogger(__name__)


def role_config(role: str, override: str | None = None) -> dict:
    cfg = dict(load_config("models")["roles"][role])
    if override:
        cfg["model_id"] = override
    return cfg


def cost_usd(model_id: str, usage: dict) -> float | None:
    p = load_config("model_prices").get(model_id)
    if not p:
        return None
    return (usage.get("inputTokens", 0) * p["input"] + usage.get("outputTokens", 0) * p["output"]
            + usage.get("cacheReadInputTokens", 0) * p.get("cache_read", p["input"])
            + usage.get("cacheWriteInputTokens", 0) * p.get("cache_write", p["input"])) / 1_000_000


@functools.cache
def _bedrock():
    import boto3
    from botocore.config import Config

    return boto3.client("bedrock-runtime", region_name="us-east-1",
                        config=Config(retries={"mode": "adaptive", "max_attempts": 6}, read_timeout=120))


class BudgetStop(RuntimeError):
    pass


# App Hub LLM usage: who asked (Slack user, set per message by the worker). Token counts only, never content.
CALLER = contextvars.ContextVar("apphub_caller", default=None)


def hub(model: str, usage: dict | None, feature: str | None, t0: float, ok: bool = True) -> None:
    try:
        from invbot import apphub_usage

        who = CALLER.get() or {}
        apphub_usage.report(app="invbot", model=model, tokens=apphub_usage.tokens_from({"usage": usage or {}}),
                            slack_user=who.get("user"), slack_team=who.get("team"), feature=feature, ok=ok,
                            latency_ms=int((time.monotonic() - t0) * 1000))
    except Exception as e:  # noqa: BLE001 — never let reporting break a reply
        logging.getLogger(__name__).debug("apphub usage skipped: %s", type(e).__name__)


def converse(role: str, content: list[dict], *, system: str | None = None, override: str | None = None,
             record_spend: bool = True) -> tuple[str, dict]:
    """One Converse call. Returns (text, {"model", "usage", "cost_usd"}). Raises BudgetStop past the hard cap."""
    from invbot import budget

    if record_spend and budget.guard().mode == budget.HARD_STOP:
        raise BudgetStop(budget.guard().describe())
    cfg = role_config(role, override)
    kwargs = {"modelId": cfg["model_id"], "messages": [{"role": "user", "content": content}],
              "inferenceConfig": {"maxTokens": cfg.get("max_tokens", 1500),
                                  "temperature": cfg.get("temperature", 0.0)}}
    if system:
        kwargs["system"] = [{"text": system}]
    t0 = time.monotonic()
    try:
        resp = _bedrock().converse(**kwargs)
    except Exception:
        hub(cfg["model_id"], None, role, t0, ok=False)
        raise
    usage = resp.get("usage", {})
    hub(cfg["model_id"], usage, role, t0)
    cost = cost_usd(cfg["model_id"], usage)
    if record_spend and cost:
        budget.add(cost)
    text = "".join(c.get("text", "") for c in resp["output"]["message"]["content"])
    return text, {"model": cfg["model_id"], "usage": usage, "cost_usd": cost}


def parse_json(text: str):
    """First JSON object or array in a model reply (models sometimes wrap it in prose or fences)."""
    starts = [i for i in (text.find("{"), text.find("[")) if i >= 0]
    if not starts:
        raise ValueError("no JSON in model reply")
    start = min(starts)
    end = max(text.rfind("}"), text.rfind("]"))
    return json.loads(text[start:end + 1])
