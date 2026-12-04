"""Shared HTTP client. Generic browser-ish UA for public feeds; SEC gets its required contact UA."""

from __future__ import annotations

import functools

import httpx

BROWSER_UA = "Mozilla/5.0 (compatible; invbot/0.1)"


@functools.cache
def client() -> httpx.Client:
    return httpx.Client(timeout=20, follow_redirects=True, headers={"User-Agent": BROWSER_UA})


@functools.cache
def sec_client() -> httpx.Client:
    from invbot.secrets import edgar_user_agent

    return httpx.Client(timeout=20, follow_redirects=True,
                        headers={"User-Agent": edgar_user_agent(), "Accept-Encoding": "gzip, deflate"})
