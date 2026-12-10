"""Repeat detection: known stories in the prompt, repeats dropped, new developments kept, one alert per story."""

from datetime import UTC, datetime

from invbot import jobs
from invbot.news import store, triage
from invbot.news.items import Item
from invbot.watches.model import Watch

NOW = datetime(2026, 12, 10, 15, 0, tzinfo=UTC)
SPCX = Watch(id="spcx", name="Space Exploration Technologies Corp", ticker="SPCX", relationship="holding")


def _it(i, title):
    return Item(id=i, watch_id="spcx", source="Yahoo", title=title, text="", url=None, published=NOW.isoformat())


def test_apply_marks_repeats_and_developments():
    known = [{"key": "K1", "story": "s-merger", "summary": "SpaceX and Tesla ended merger talks", "first": "2026-12-08"}]
    items = [_it("a", "Tesla, SpaceX scrap merger"), _it("b", "SpaceX and Tesla sign merger after all"),
             _it("c", "SpaceX AI revenue up 830%"), _it("d", "SpaceX AI revenue soars 830%")]
    results = [{"i": 1, "about": "company", "materiality": 3, "story": "K1", "new_development": False},
               {"i": 2, "about": "company", "materiality": 3, "story": "K1", "new_development": True},
               {"i": 3, "about": "company", "materiality": 3, "story": None},
               {"i": 4, "about": "company", "materiality": 3, "same_as": 3}]
    triage.apply(SPCX, items, results, "m", known)
    assert (items[0].story, items[0].repeat) == ("s-merger", True)
    assert (items[1].story, items[1].repeat) == ("s-merger", False)
    assert (items[2].story, items[2].repeat) == ("c", False)
    assert (items[3].story, items[3].repeat) == ("c", True)
    assert "KNOWN STORIES" in triage.build_prompt(SPCX, items, known)
    assert "K1. (2026-12-08) SpaceX and Tesla ended merger talks" in triage.build_prompt(SPCX, items, known)


def test_story_memory_round_trip(monkeypatch):
    monkeypatch.setattr(store, "recent_alerts", lambda now: [
        {"watch_id": "ant", "label": "Anthropic", "story": "s-x", "summary": "Anthropic lockup expires"},
        {"watch_id": "spcx", "label": "SpaceX", "story": "s-own", "summary": "own alert"}])
    seen = {"ids": {}, "titles": []}
    first = _it("c", "SpaceX AI revenue up 830%")
    first.story, first.summary, first.materiality, first.about = "c", "AI revenue up 830%", 3, "company"
    store.update_stories(seen, [first], NOW)
    rep = _it("e", "830% AI revenue jump explained")
    rep.story, rep.repeat, rep.materiality, rep.about = "c", True, 0, "company"
    store.update_stories(seen, [rep], NOW)
    assert seen["stories"][0]["mentions"] == 2
    known = store.known_stories(seen, "spcx", NOW)
    assert [(k["key"], k["story"]) for k in known] == [("K1", "c"), ("K2", "s-x")]    # own alerts not doubled
    assert known[1]["watch"] == "alerted for Anthropic"


def test_one_alert_per_story(monkeypatch):
    claimed, posted = set(), []

    def claim(key, ttl=0):
        if key in claimed:
            return False
        claimed.add(key)
        return True

    monkeypatch.setattr(jobs.state, "claim_once", claim)
    monkeypatch.setattr(jobs.state, "put", lambda *a, **k: None)
    monkeypatch.setattr(jobs, "in_alert_hours", lambda now: True)
    monkeypatch.setattr(jobs, "_latest", lambda w: {})
    monkeypatch.setattr(jobs.news_store, "record_alert", lambda *a: None)
    monkeypatch.setattr(jobs.slack, "post", lambda ch, text, **k: posted.append(text) or {"channel": "C", "ts": "1"})
    item = {"id": "c", "story": "c", "summary": "AI revenue up 830%", "url": None, "source": "Yahoo"}
    jobs.send_alert(SPCX, item)
    jobs.send_alert(SPCX, item)                                  # queued twice overnight
    jobs.send_alert(SPCX, {**item, "id": "m", "story": "m", "summary": "Merger signed"})  # new story → alerts
    jobs.send_alert(SPCX, {**item, "id": "dev2", "story": "c", "summary": "Revenue restated"})   # development
    assert len(posted) == 3
