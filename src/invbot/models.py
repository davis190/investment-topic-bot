"""Model roles, single Converse calls, and cost metering. Model IDs come only from config/models.yaml."""

from __future__ import annotations

import functools
import json
import logging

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
    resp = _bedrock().converse(**kwargs)
    usage = resp.get("usage", {})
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
