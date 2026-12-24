"""Runtime settings (env vars) and packaged YAML config."""

from __future__ import annotations

import functools
import os
from dataclasses import dataclass
from importlib import resources

import yaml

# Slack channel names. Free Slack has no sidebar sections, so every channel shares one prefix to stay grouped.
CHANNEL_PREFIX = "inv-"
ALERTS_CHANNEL = f"{CHANNEL_PREFIX}alerts"
ASK_CHANNEL = f"{CHANNEL_PREFIX}ask"
OPS_CHANNEL = f"{CHANNEL_PREFIX}ops"
PORTFOLIO_CHANNEL = f"{CHANNEL_PREFIX}portfolio"
PRIVATE_CHANNEL = f"{CHANNEL_PREFIX}private-investments"


@dataclass(frozen=True)
class Settings:
    data_bucket: str | None
    state_table: str | None
    agent_queue_url: str | None
    ssm_prefix: str
    finnhub_key_param: str
    local_data_dir: str
    stage: str
    ops_channel: str

    @property
    def is_aws(self) -> bool:
        return bool(self.data_bucket)


@functools.cache
def get_settings() -> Settings:
    return Settings(
        data_bucket=os.environ.get("DATA_BUCKET"),
        state_table=os.environ.get("STATE_TABLE"),
        agent_queue_url=os.environ.get("AGENT_QUEUE_URL"),
        ssm_prefix=os.environ.get("SSM_PREFIX", "/invbot"),
        finnhub_key_param=os.environ.get("FINNHUB_KEY_PARAM", "/finnhub/api-key"),
        local_data_dir=os.environ.get("INVBOT_LOCAL_DATA", "data"),
        stage=os.environ.get("STAGE", "local"),
        ops_channel=os.environ.get("OPS_CHANNEL", OPS_CHANNEL),
    )


@functools.cache
def load_config(name: str) -> dict:
    """Load a YAML file packaged under invbot/config/."""
    text = resources.files("invbot.config").joinpath(f"{name}.yaml").read_text()
    return yaml.safe_load(text) or {}
