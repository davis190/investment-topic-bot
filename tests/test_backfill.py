"""First collect backfills 30 days (digest only, no alerts); private names read 7 days; digests select by
collection time; old stories carry their date; all-quiet digests aren't posted."""

from datetime import UTC, datetime, timedelta

from invbot import digest, jobs
from invbot.news import collect, fetch, triage
from invbot.news.items import Item
from invbot.storage import LocalStorage
from invbot.watches.model import Watch

NOW = datetime(2026, 12, 5, 18, 0, tzinfo=UTC)
ZUS = Watch(id="zus", name="Zus Health", relationship="private", domain="zushealth.com")


def _news(days_ago: float, n: int) -> Item:
    pub = (NOW - timedelta(days=days_ago)).isoformat()
    return Item(id=f"i{n}", watch_id="zus", source="s", title=f"Zus story number {n} about topic{n}", text="",
                url=None, published=pub)


def test_backfill_then_private_window(monkeypatch, tmp_path):
    windows = []
    stories = [_news(20, 1), _news(5, 2), _news(1, 3)]

    def fake_google(w, name=None, days=None):
        windows.append(days)
        return [s for s in stories if s.published >= (NOW - timedelta(days=days)).isoformat()]

    def fake_triage(w, items, override=None, known=None):
        for it in items:
            it.triaged_by, it.materiality, it.about, it.story = "m", 2, "company", it.id
        return {"cost_usd": 0.0}

    monkeypatch.setattr(fetch, "google_news", fake_google)
    monkeypatch.setattr(fetch, "discover_feeds", lambda d: [])
    monkeypatch.setattr(triage, "triage", fake_triage)
    store = LocalStorage(tmp_path)

    first = collect.collect_watch(ZUS, store, NOW)
    assert first["meta"]["backfill"] is True and windows[-1] == 30
    assert {i.id for i in first["items"]} == {"i1", "i2", "i3"}
    assert all(i.collected for i in first["items"])

    stories.append(_news(6, 4))                                    # late-indexed small-company story
    second = collect.collect_watch(ZUS, store, NOW + timedelta(hours=2))
    assert second["meta"]["backfill"] is False and windows[-1] == 7
    assert [i.id for i in second["items"]] == ["i4"]

    nvda = Watch(id="nvda", name="NVIDIA", ticker="NVDA", relationship="holding")
    assert collect.lookback(nvda, False) == timedelta(hours=48)


def test_backfill_never_alerts(monkeypatch):
    big = Item(id="x", watch_id="zus", source="s", title="t", text="", url=None,
               published=NOW.isoformat(), importance=99)
    sent = []
    monkeypatch.setattr(jobs, "Registry", lambda: type("R", (), {"get": lambda self, _id: ZUS})())
    monkeypatch.setattr(jobs, "get_storage", lambda: None)
    monkeypatch.setattr(jobs.news_store, "put_items", lambda items: None)
    monkeypatch.setattr(jobs.state, "claim_once", lambda *a, **k: True)
    monkeypatch.setattr(jobs, "send_alert", lambda w, it: sent.append(it))
    monkeypatch.setattr(jobs.budget, "guard", lambda: type("G", (), {"mode": "ok"})())
    import invbot.news.collect as c

    monkeypatch.setattr(c, "collect_watch", lambda w, s: {"items": [big], "meta": {"backfill": True}})
    jobs.collect_watch({"watch_id": "zus"})
    assert sent == []
    monkeypatch.setattr(c, "collect_watch", lambda w, s: {"items": [big], "meta": {"backfill": False}})
    jobs.collect_watch({"watch_id": "zus"})
    assert len(sent) == 1


def test_old_stories_show_their_date():
    old = {"summary": "Raised a Series B", "published": "2026-11-12T10:00:00+00:00",
           "collected": "2026-12-05T18:00:00+00:00", "url": "https://x", "source": "TechCrunch"}
    assert "Raised a Series B (Nov 12) — <https://x|TechCrunch>" in digest.item_line(old)
    fresh = {**old, "published": "2026-12-05T09:00:00+00:00"}
    assert "(Dec" not in digest.item_line(fresh)


def test_quiet_digest_not_posted(monkeypatch):
    posts = []
    monkeypatch.setattr(jobs.slack, "post", lambda *a, **k: posts.append(a) or {"ts": "1", "channel": "C"})
    jobs.post_digest("private-investments", [(ZUS, [], {})], NOW)
    assert posts == []
