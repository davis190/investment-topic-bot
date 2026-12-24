from datetime import UTC, datetime

from invbot.handlers.dispatcher import due_jobs
from invbot.handlers.slack_ingress import should_handle
from invbot.slack.verify import verify_signature


def test_event_filter():
    assert should_handle({"type": "app_mention", "text": "hi"})
    assert should_handle({"type": "message", "channel_type": "im"})
    assert not should_handle({"type": "message", "channel_type": "channel"})
    assert not should_handle({"type": "message", "channel_type": "im", "bot_id": "B1"})
    assert not should_handle({"type": "message", "channel_type": "im", "subtype": "message_changed"})


def test_signature():
    import hashlib
    import hmac

    ts, body = "1700000000", "a=b"
    sig = "v0=" + hmac.new(b"s", f"v0:{ts}:{body}".encode(), hashlib.sha256).hexdigest()
    assert verify_signature("s", ts, body, sig, now=1700000010)
    assert not verify_signature("s", ts, body, sig, now=1700009999)


def _jobs(now, health=True, slots=frozenset()):
    return {j["job"]: j for j in due_jobs(now, health, slots)}


def test_dispatcher_jobs():
    # Mon 2026-12-07; CST = UTC-6
    at = lambda h, m=5: datetime(2026, 12, 7, h + 6, m, tzinfo=UTC)
    assert set(_jobs(at(8))) == {"source_health", "collect"}
    assert set(_jobs(at(12))) == {"collect", "quotes"}
    assert "source_health" in _jobs(at(12), health=False)
    assert "ticker_refresh" in _jobs(at(5))
    assert "alert_flush" in _jobs(at(7))
    assert "close_snapshot" in _jobs(at(15, 35)) and "quotes" not in _jobs(at(15, 35))
    d = _jobs(at(9, 3), slots={"09:00", "07:00"})["digest"]
    assert d["slot"] == "09:00" and d["dedupe"] == "JOB#digest#2026-12-07#09:00"
    assert "digest" not in _jobs(at(9, 20), slots={"09:00"})


def test_collect_buckets():
    from datetime import timedelta

    def collect_keys(start):
        out = set()
        for q in range(24 * 4):
            jobs = due_jobs(start + timedelta(minutes=15 * q), True)
            out |= {j["dedupe"] for j in jobs if j["job"] == "collect"}
        return out

    mon = collect_keys(datetime(2026, 12, 7, 6, 0, tzinfo=UTC))        # Mon 00:00 CT → Tue 00:00 CT
    assert sum("#d" in k for k in mon) == 8                            # 06–22 CT every 2 h
    assert sum("#o" in k for k in mon) == 2                            # one run 00–06, one 22–24 CT
    sat = collect_keys(datetime(2026, 12, 12, 6, 0, tzinfo=UTC))
    assert len(sat) == 4 and all("#o" in k for k in sat)
    assert not any(j["job"] == "quotes" for j in due_jobs(datetime(2026, 12, 12, 18, 0, tzinfo=UTC), True))


def test_resolve_channel_falls_back_to_unprefixed_name(monkeypatch):
    from invbot.slack import api

    monkeypatch.setattr(api, "channel_ids", lambda: {"portfolio": "C1", "inv-alerts": "C2"})
    assert api.resolve_channel("inv-portfolio") == "C1"      # not renamed yet
    assert api.resolve_channel("#inv-alerts") == "C2"      # renamed
    assert api.resolve_channel("C9ABC") == "C9ABC"
