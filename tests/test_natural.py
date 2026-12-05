"""Plain-language routing: exact-command fast path, router → card / read / question, edit ops."""

from conftest import TICKERS, MemoryBackend

from invbot.commands import Commands
from invbot.intake import Route
from invbot.watches.parse import Row
from invbot.watches.registry import Registry


def _card(reply):
    return reply.blocks[0]["text"]["text"]


def _save(c, reply):
    return c.confirm(reply.blocks[-1]["elements"][0]["value"])


def make(route: Route):
    seen = []

    def router(text, images, watchlist=None, history=None):
        seen.append({"text": text, "watchlist": watchlist, "history": history})
        return route

    c = Commands(Registry(MemoryBackend()), tickers=lambda: TICKERS, router=router)
    _save(c, c.run("add NVDA holding 12 @ 100\nAMD watch"))
    return c, seen


def test_exact_only_for_well_formed_commands():
    c, _ = make(Route())
    assert c.exact("list") is not None
    assert c.exact("show nvda") is not None
    assert c.exact("show me what's new with nvidia") is None       # → router, not `show`
    assert c.exact("remove the chip company") is None
    assert c.exact("set nvda move_pct 5") is not None
    assert c.exact("set nvda vibes high") is None
    assert c.exact("add NVDA holding 12 @ 118") is not None
    assert c.exact("add AMD to my watch list please") is None
    assert c.exact("why is nvda down?") is None


def test_question_falls_through():
    c, seen = make(Route(intent="question"))
    assert c.natural("why is nvda down?", history="earlier: hi") is None
    assert seen[0]["history"] == "earlier: hi"
    assert {w["id"] for w in seen[0]["watchlist"]} == {"nvda", "amd"}


def test_read_runs_only_read_commands():
    c, _ = make(Route(intent="read", command="list holding"))
    assert "NVIDIA" in c.natural("what do I own?").text
    c, _ = make(Route(intent="read", command="remove nvda"))
    assert c.natural("x") is None and c.reg.get("nvda")


def test_bought_more_uses_weighted_average_and_needs_save():
    c, _ = make(Route(intent="change", ops=[{"op": "bought", "company": "nvda", "shares": 8, "price": 125}]))
    r = c.natural("bought 8 more nvda at 125")
    assert r.text == "Make 1 change?"
    assert "12 → 20 sh @ $110.00 avg" in _card(r)
    assert c.reg.get("nvda").position["shares"] == 12            # nothing saved yet
    _save(c, r)
    assert c.reg.get("nvda").position == {"shares": 20, "cost_basis": 110.0}


def test_mixed_add_and_edits():
    ops = [{"op": "sold", "company": "nvda", "shares": None},
           {"op": "set", "company": "nvda", "field": "relationship", "value": "interest"},
           {"op": "remove", "company": "amd"},
           {"op": "set", "company": "brk-b", "field": "move_pct", "value": "5"},
           {"op": "set", "company": "ghost", "field": "thesis", "value": "x"}]
    rows = [Row(raw="BRK-B", name_tokens=["BRK-B"], relationship="buy_watch")]
    c, _ = make(Route(intent="change", rows=rows, ops=ops))
    r = c.natural("sold all my nvda, drop amd, start watching brk-b with 5% moves")
    assert r.text == "Add 1 and make 4 changes?"
    card = _card(r)
    assert "sold all" in card and "Remove *Advanced" in card and "move_pct → 5%" in card
    assert ":x: `ghost` isn't on your list" in card
    _save(c, r)
    nvda = c.reg.get("nvda")
    assert nvda.position is None and nvda.relationship == "interest"
    assert c.reg.get("amd") is None
    assert c.reg.get("brk-b").triggers == {"move_pct": 5.0}


def test_clearing_a_field_sticks():
    c, _ = make(Route())
    c.run("set nvda thesis AI capex")
    c.run("set nvda move_pct 5")
    c.run("set nvda thesis none")
    c.run("set nvda move_pct off")
    c.run("position nvda none")
    w = c.reg.get("nvda")
    assert w.thesis is None and w.triggers == {} and w.position is None
    _save(c, c.run("add NVDA holding"))          # re-adding still keeps earlier settings
    c.run("set nvda thesis kept")
    _save(c, c.run("add NVDA holding"))
    assert c.reg.get("nvda").thesis == "kept"
