from invbot import apphub_feedback, feedback_log


def _fakes(monkeypatch, thread):
    posted, logged = [], []
    monkeypatch.setattr(feedback_log.slack, "_get", lambda method, **kw: {"messages": thread})
    monkeypatch.setattr(feedback_log.slack, "post", lambda ch, text, **kw: posted.append(text) or {"ts": "9"})
    monkeypatch.setattr(feedback_log, "get_secret", lambda name: "xoxb-test")
    monkeypatch.setattr(apphub_feedback, "_download", lambda token, url: b"png")
    monkeypatch.setattr(apphub_feedback, "log", lambda **kw: logged.append(kw) or "FB-ABCDEF")
    return posted, logged


def test_thread_log_request_keeps_thread_and_files(monkeypatch):
    thread = [{"user": "U1", "text": "how is NVDA doing?", "ts": "1.0"},
              {"bot_id": "B1", "text": "Up 3% on earnings", "ts": "1.1",
               "files": [{"name": "chart.png", "mimetype": "image/png", "url_private": "https://files.slack.com/c"}]},
              {"user": "U1", "text": "<@UINV> log this bug: digest repeats stories", "ts": "1.2"}]
    posted, logged = _fakes(monkeypatch, thread)
    ev = {"type": "app_mention", "channel": "C1", "user": "U1", "team": "T1", "ts": "1.2", "thread_ts": "1.0",
          "text": "<@UINV> log this bug: digest repeats stories"}
    assert feedback_log.handle(ev)
    kw = logged[0]
    assert kw["app"] == "invbot" and kw["text"] == "digest repeats stories"
    assert len(kw["context"]["messages"]) == 3 and kw["files"] == [("chart.png", b"png", "image/png")]
    assert kw["reporter"] == {"slack": "U1", "slack_team": "T1"} and "FB-ABCDEF" in posted[0]


def test_ordinary_mentions_go_to_the_agent(monkeypatch):
    _fakes(monkeypatch, [])
    assert not feedback_log.handle({"channel": "C1", "ts": "1", "text": "<@UINV> what moved today?"})
    assert not feedback_log.handle({"channel": "C1", "ts": "1", "text": "<@UINV> log my trades"})


def test_failure_is_said_in_the_thread(monkeypatch):
    posted, _ = _fakes(monkeypatch, [{"user": "U1", "text": "x", "ts": "1"}])

    def boom(**_):
        raise RuntimeError

    monkeypatch.setattr(apphub_feedback, "log", boom)
    assert feedback_log.handle({"channel": "C1", "ts": "1", "user": "U1", "text": "<@UINV> log a feature: sector heatmap"})
    assert "couldn't log" in posted[0]
