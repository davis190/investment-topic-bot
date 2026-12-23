"""App Hub: each model call reports the Slack user who asked and the role (token counts only)."""
from types import SimpleNamespace

from invbot import apphub_usage, models


def test_converse_reports_caller_role_and_tokens(monkeypatch):
    sent = []
    resp = {"usage": {"inputTokens": 9, "outputTokens": 4}, "output": {"message": {"content": [{"text": "ok"}]}}}
    monkeypatch.setattr(models, "_bedrock", lambda: SimpleNamespace(converse=lambda **kw: resp))
    monkeypatch.setattr(apphub_usage, "report", lambda **kw: sent.append(kw))
    models.CALLER.set({"user": "U0ABC12345", "team": "T0ABC12345"})
    text, meta = models.converse("intake", [{"text": "hi"}], record_spend=False)
    assert text == "ok"
    r = sent[0]
    assert r["app"] == "invbot" and r["feature"] == "intake" and r["slack_user"] == "U0ABC12345"
    assert r["tokens"]["input"] == 9 and r["ok"] is True and r["model"] == meta["model"]
