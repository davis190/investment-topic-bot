"""SSM Parameter Store access for secrets (cached per Lambda container)."""

from __future__ import annotations

import functools
import os

import boto3

from invbot.settings import get_settings


@functools.cache
def _ssm():
    return boto3.client("ssm")


@functools.cache
def get_param(path: str) -> str:
    """Any SSM parameter by absolute path (decrypted)."""
    return _ssm().get_parameter(Name=path, WithDecryption=True)["Parameter"]["Value"]


def get_secret(name: str) -> str:
    """Return /invbot/<name>. Env var INVBOT_<NAME> overrides (local dev / tests)."""
    env_key = "INVBOT_" + name.upper().replace("/", "_")
    if env_key in os.environ:
        return os.environ[env_key]
    return get_param(f"{get_settings().ssm_prefix}/{name}")


def finnhub_key() -> str:
    return os.environ.get("INVBOT_FINNHUB_KEY") or get_param(get_settings().finnhub_key_param)


def edgar_user_agent() -> str:
    """SEC requires a declared User-Agent with contact info; kept in SSM, not in the repo."""
    return get_secret("edgar_user_agent")
