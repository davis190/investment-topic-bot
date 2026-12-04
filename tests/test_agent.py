from invbot.agent import expand_links, tool_config, ungrounded_figures
from invbot.handlers.slack_ingress import should_handle
from invbot.handlers.worker import ADD_HINT


def test_grounding_accepts_rounding_and_units():
    tools = ['{"price": {"last": 138.81, "day_pct": -7.8123}, "position": {"pl": 188.1, "pl_pct": 15.675}}',
             '{"metrics": {"marketCapitalization": 3380000.5, "peTTM": 104.21}}']
    ok = "Price $138.81, down -7.81% today; P/L +$188 (+15.7%). Market cap $3.38T, P/E 104.2x."
    assert ungrounded_figures(ok, tools) == []
    assert ungrounded_figures("Target $250 and up 12%", tools) == ["$250", "12%"]


def test_links():
    links = {"L1": "https://x/a", "L12": "https://y/b"}
    assert expand_links("<L1|Reuters> (L12) [L1] L99", links) == \
        "<https://x/a|Reuters> <https://y/b|source> <https://x/a|source> L99"


def test_tool_specs():
    names = [t["toolSpec"]["name"] for t in tool_config()["tools"]]
    assert {"get_company", "get_news", "web_search", "remember"} <= set(names)
    news = next(t for t in tool_config()["tools"] if t["toolSpec"]["name"] == "get_news")
    assert news["toolSpec"]["inputSchema"]["json"]["required"] == ["company"]


def test_routing():
    in_thread = lambda c, t: (c, t) == ("C1", "100.0")
    reply = {"type": "message", "channel": "C1", "ts": "101.0", "thread_ts": "100.0", "text": "why?"}
    assert should_handle(reply, "UBOT", in_thread)
    assert not should_handle({**reply, "thread_ts": "50.0"}, "UBOT", in_thread)
    assert not should_handle({**reply, "text": "<@UBOT> why?"}, "UBOT", in_thread)     # app_mention covers it
    top = {"type": "message", "channel": "CASK", "ts": "1.0", "text": "q"}
    assert should_handle(top, "UBOT", in_thread, ask_channel="CASK")
    assert not should_handle({**top, "channel": "COTHER"}, "UBOT", in_thread, ask_channel="CASK")
    assert should_handle({"type": "reaction_added", "item": {}})


def test_add_hint():
    assert ADD_HINT.search("I bought 10 nvda at 120")
    assert ADD_HINT.search("add AMD to my watch list")
    assert ADD_HINT.search("15 shares @ $118")
    assert not ADD_HINT.search("why is nvidia down today?")
