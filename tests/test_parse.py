from invbot.watches.parse import parse_add, parse_line


def test_holding_with_position():
    r = parse_line("NVDA holding 12 @ 118.40")
    assert r.ticker_candidate == "NVDA" and r.relationship == "holding"
    assert (r.shares, r.cost_basis) == (12, 118.40)


def test_position_implies_holding_and_commas():
    r = parse_line("nvda 1,200 shares @ $1,050.5")
    assert r.relationship == "holding" and r.shares == 1200 and r.cost_basis == 1050.5


def test_private_with_domain_and_quoted_name():
    r = parse_line('"Scale AI" private https://www.scale.com/about')
    assert r.identifier == "Scale AI" and r.relationship == "private" and r.domain == "scale.com"


def test_unquoted_multiword_name_and_short_tld():
    r = parse_line("Thinking Machines private x.ai")
    assert r.identifier == "Thinking Machines" and r.domain == "x.ai"


def test_class_share_ticker_is_not_a_domain():
    r = parse_line("BRK.B interest")
    assert r.ticker_candidate == "BRK.B" and r.domain is None


def test_comma_list_and_lines():
    rows = parse_add("nvda, amd\nAnthropic private anthropic.com; AMD watch")
    assert [r.identifier for r in rows] == ["nvda", "amd", "Anthropic", "AMD"]
    assert rows[3].relationship == "buy_watch"


def test_position_on_non_holding_is_an_error():
    assert parse_line("AMD watch 5 @ 100").errors


def test_junk_after_relationship_is_reported():
    assert "didn't understand `banana`" in parse_line("NVDA holding banana").errors[0]
