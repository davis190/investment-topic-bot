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


def test_dispatcher_jobs():
    eight_ct = datetime(2026, 12, 7, 14, 5, tzinfo=UTC)      # 08:05 CST
    assert [j["job"] for j in due_jobs(eight_ct, health_checked=True)] == ["source_health"]
    noon_ct = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)
    assert due_jobs(noon_ct, health_checked=True) == []
    assert [j["job"] for j in due_jobs(noon_ct, health_checked=False)] == ["source_health"]
    five_ct = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
    assert [j["job"] for j in due_jobs(five_ct, health_checked=True)] == ["ticker_refresh"]
