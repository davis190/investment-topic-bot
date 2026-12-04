def _save_from_card(cmds, reply):
    token = reply.blocks[-1]["elements"][0]["value"]
    return cmds.confirm(token)


def test_add_confirm_list_show(cmds):
    r = cmds.run('add NVDA holding 12 @ 118.40\nAnthropic private anthropic.com')
    assert r.text == "Add 2 companies?"
    card = r.blocks[0]["text"]["text"]
    assert "*NVIDIA Corp (NVDA)* — Holding · 12 sh @ $118.40" in card
    assert "*Anthropic* — Private investment · anthropic.com · daily → #private-investments" in card
    assert cmds.reg.all() == []                       # nothing saved before ✅
    assert "Saved 2" in _save_from_card(cmds, r).text
    assert cmds.reg.get("nvda").cik == "0001045810"
    listing = cmds.run("list").text
    assert "*Holding* (1)" in listing and "*Private investment* (1)" in listing
    show = cmds.run("show nvidia corp").text
    assert "SEC CIK: 0001045810" in show and "Weekdays" not in show and "Every day at 9:00 AM CT" in show


def test_confirm_is_single_use(cmds):
    r = cmds.run("add AMD watch")
    _save_from_card(cmds, r)
    assert "expired" in _save_from_card(cmds, r).text


def test_bad_lines_are_shown_and_not_saved(cmds):
    r = cmds.run("add AMD watch 5 @ 100")
    assert ":x:" in r.blocks[0]["text"]["text"] and r.blocks[-1]["type"] == "context"


def test_unknown_ticker_saved_as_name(cmds):
    r = cmds.run("add ZZZZ")
    assert "isn't an SEC-listed ticker" in r.blocks[0]["text"]["text"]


def test_set_and_position(cmds):
    _save_from_card(cmds, cmds.run("add AMD watch"))
    assert "trim_above → 220" in cmds.run("set amd trim_above 220").text
    assert "thesis saved" in cmds.run("set AMD thesis MI-series wins hyperscaler share").text
    assert "Mon/Wed/Fri at 7:00 AM CT" in cmds.run("set amd cadence M/W/F 7am").text
    assert "competitors → NVDA, Intel" in cmds.run("set amd competitors NVDA, Intel").text
    r = cmds.run("position amd 10 @ 150")
    assert "relationship → holding" in r.text
    w = cmds.reg.get("amd")
    assert w.position == {"shares": 10.0, "cost_basis": 150.0} and w.triggers == {"trim_above": 220.0}
    assert "unknown field" in cmds.run("set amd colour blue").text


def test_readd_keeps_thesis(cmds):
    _save_from_card(cmds, cmds.run("add NVDA interest"))
    cmds.run("set nvda thesis capex")
    _save_from_card(cmds, cmds.run("add NVDA holding 1 @ 100"))
    w = cmds.reg.get("nvda")
    assert w.thesis == "capex" and w.relationship == "holding"


def test_remove_and_unknown(cmds):
    _save_from_card(cmds, cmds.run("add AMD"))
    assert "Removed" in cmds.run("remove amd").text
    assert cmds.reg.all() == []
    assert "Unknown command" in cmds.run("frobnicate").text
