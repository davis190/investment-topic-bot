"""Collect → dedupe → triage → score for one watch. Called once per watch per collect run (fan-out via SQS)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from invbot.models import BudgetStop
from invbot.news import fetch, triage
from invbot.news.items import Item, cluster, title_tokens
from invbot.news.store import known_stories, load_seen, log_triage, save_seen, update_stories
from invbot.settings import load_config
from invbot.storage import Storage
from invbot.watches.model import Watch

log = logging.getLogger(__name__)
FEED_RECHECK_DAYS = 30


def _safe(name: str, fn: Callable[[], list[Item]], errors: list[str]) -> list[Item]:
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 — one bad source never blocks the rest
        log.warning("source %s failed: %s", name, e)
        errors.append(f"{name}: {type(e).__name__}")
        return []


def lookback(w: Watch, backfill: bool) -> timedelta:
    """How far back a run reads. Dedupe (seen ids + titles) stops repeats, so a long window only costs fetches."""
    cfg = load_config("news")["collect"]
    if backfill:
        return timedelta(days=cfg["backfill_days"])
    if w.relationship == "private":
        return timedelta(days=cfg["private_lookback_days"])
    return timedelta(hours=cfg["lookback_hours"])


def fetch_all(w: Watch, seen: dict, now: datetime, errors: list[str],
              window: timedelta | None = None) -> tuple[list[Item], list[Item]]:
    """Returns (filings, news) — raw, unfiltered."""
    cfg = load_config("news")
    window = window or timedelta(hours=cfg["collect"]["lookback_hours"])
    since = now - window
    days = max(cfg["google_news_days"], window.days)
    filings, news = [], []
    if w.cik:
        filings += _safe("edgar", lambda: fetch.edgar_filings(w, since), errors)
    if w.ticker:
        news += _safe("finnhub", lambda: fetch.finnhub_news(w, now, days=days), errors)
        news += _safe("yahoo", lambda: fetch.yahoo_rss(w), errors)
    news += _safe("google", lambda: fetch.google_news(w, days=days), errors)
    if w.domain:
        checked = seen.get("feeds_checked")
        if not checked or checked < (now - timedelta(days=FEED_RECHECK_DAYS)).isoformat():
            seen["feeds"] = _safe("discover", lambda: fetch.discover_feeds(w.domain), errors) or []
            seen["feeds_checked"] = now.isoformat()
        for url in seen.get("feeds") or []:
            news += _safe("feed", lambda u=url: fetch.feed(w, u), errors)
    for comp in w.competitors:
        got = _safe("google-competitor", lambda c=comp: fetch.google_news(w, name=c, days=days), errors)
        news += sorted(got, key=lambda i: i.published, reverse=True)[: cfg["competitor_items_per_run"]]
    return filings, news


def select_new(filings: list[Item], news: list[Item], seen: dict, now: datetime,
               window: timedelta | None = None) -> tuple[list[Item], list[Item]]:
    cfg = load_config("news")["collect"]
    cutoff = (now - (window or timedelta(hours=cfg["lookback_hours"]))).isoformat()
    fresh = lambda xs: [i for i in xs if i.id not in seen["ids"] and i.published >= cutoff]
    new_filings = list({i.id: i for i in fresh(filings)}.values())
    candidates = sorted({i.id: i for i in fresh(news)}.values(), key=lambda i: i.published, reverse=True)
    known = [frozenset(t[1]) for t in seen["titles"]]
    new_news = cluster(candidates, known)
    dropped = {i.id for i in candidates} - {i.id for i in new_news}
    for i in candidates:            # duplicates are "seen" too, so they don't come back next run
        if i.id in dropped:
            seen["ids"][i.id] = i.published
    return new_filings, new_news[: cfg["max_new_per_watch"]]


def collect_watch(w: Watch, store: Storage, now: datetime | None = None, *, override: str | None = None) -> dict:
    """Returns {"items": [kept items], "meta": {...}}. Kept = materiality ≥ digest minimum.
    The first run for a watch is a backfill (last 30 days); meta["backfill"] tells the caller not to alert."""
    now = now or datetime.now(UTC)
    cfg = load_config("news")
    seen = load_seen(store, w.id)
    backfill = not seen.get("backfilled")
    window = lookback(w, backfill)
    errors: list[str] = []
    filings, news = fetch_all(w, seen, now, errors, window)
    new_filings, new_news = select_new(filings, news, seen, now, window)
    meta = {"fetched": len(filings) + len(news), "new": len(new_filings) + len(new_news), "errors": errors,
            "cost_usd": 0.0, "backfill": backfill}
    if new_news:
        try:
            meta.update(triage.triage(w, new_news, override=override, known=known_stories(seen, w.id, now)))
        except BudgetStop as e:
            meta["budget_stop"] = str(e)
            new_news = []          # not marked seen → retried once the budget allows
    triaged = new_filings + [i for i in new_news if i.triaged_by]
    if backfill and "budget_stop" not in meta:
        seen["backfilled"] = now.isoformat()
    for it in triaged:
        it.importance = triage.importance(w, it)
        it.collected = now.isoformat(timespec="seconds")
        seen["ids"][it.id] = it.published
        if it.kind == "news":
            seen["titles"].append([it.published, sorted(title_tokens(it.title))])
    for it in new_filings:
        it.story = it.id
    update_stories(seen, triaged, now)
    save_seen(store, w.id, seen, now)
    log_triage(store, w.id, triaged, now)
    repeats = sum(i.repeat for i in triaged)
    meta["repeats"] = repeats
    keep = [i for i in triaged if i.materiality >= cfg["importance"]["digest_min_materiality"] and not i.repeat]
    log.info("collect %s: %s, kept %d", w.id, meta, len(keep))
    return {"items": keep, "meta": meta}
