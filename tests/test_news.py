from datetime import UTC, datetime

from invbot.news import triage
from invbot.news.fetch import google_query, parse_rss, short_name
from invbot.news.items import Item, cluster, title_tokens
from invbot.watches.model import Watch

NVDA = Watch(id="nvda", name="NVIDIA Corp", ticker="NVDA", cik="0001045810", relationship="holding",
             thesis="capex keeps growing")
ANTH = Watch(id="anthropic", name="Anthropic", relationship="private", domain="anthropic.com",
             competitors=["OpenAI"], exclude_terms=["anthropic principle"])

RSS = b"""<rss><channel>
<item><title>Nvidia beats estimates - Reuters</title><link>https://x/1</link>
<pubDate>Fri, 04 Dec 2026 14:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Second &amp; story</title><link>https://x/2</link><description>&lt;b&gt;Body&lt;/b&gt;</description>
<pubDate>bad date</pubDate></item>
</channel></rss>"""


def _item(i, title, published="2026-12-04T10:00:00+00:00"):
    return Item(id=str(i), watch_id="nvda", source="s", title=title, text="", url=None, published=published)


def test_parse_rss():
    items = parse_rss(RSS, "nvda", "Google News")
    assert items[0].source == "Reuters" and items[0].published == "2026-12-04T14:00:00+00:00"
    assert items[1].title == "Second & story" and items[1].text == "Body"


def test_queries_and_names():
    assert short_name("Anthropic, PBC") == "Anthropic" and short_name("NVIDIA CORP") == "NVIDIA"
    assert google_query(NVDA) == '"NVIDIA"'
    assert google_query(ANTH) == '("Anthropic" OR "anthropic.com") -"anthropic principle"'
    assert google_query(ANTH, name="OpenAI") == '"OpenAI"'


def test_cluster_drops_reworded_duplicates():
    a = _item(1, "Nvidia beats Q3 estimates as data center revenue jumps - Reuters")
    b = _item(2, "Nvidia beats Q3 estimates as data center revenue jumps - CNBC")
    c = _item(3, "Nvidia CEO testifies before Senate")
    known = [title_tokens("Nvidia CEO testifies before the Senate committee")]
    kept = cluster([a, b, c], known)
    assert [i.id for i in kept] == ["1"]


def test_triage_apply_importance_and_duplicates():
    items = [_item(1, "Nvidia guidance cut"), _item(2, "Nvidia cuts guidance again"), _item(3, "Top 10 AI stocks")]
    results = [
        {"i": 1, "about": "company", "event": "guidance", "materiality": 3, "direction": "hurts", "summary": "Cut."},
        {"i": 2, "about": "company", "event": "guidance", "materiality": 3, "direction": "hurts", "summary": "Dup",
         "same_as": 1},
        {"i": 3, "about": "unrelated", "materiality": 2, "summary": "listicle"},
    ]
    triage.apply(NVDA, items, results, "m")
    assert items[0].materiality == 3 and triage.importance(NVDA, items[0]) == 100
    assert items[1].materiality == 0 and items[1].extra["same_as"] == "1"
    assert items[2].materiality == 0
    comp = _item(4, "OpenAI raises")
    triage.apply(ANTH, [comp], [{"i": 1, "about": "competitor", "competitor": "OpenAI", "materiality": 3}], "m")
    assert triage.importance(ANTH, comp) == 48          # 0.8 × 0.6 × 100


def test_prompt_carries_context():
    p = triage.build_prompt(ANTH, [_item(1, "Anthropic raises $10B")])
    assert "INVESTOR IN THIS PRIVATE COMPANY" in p and "Competitors they track: OpenAI" in p
    assert "1. (s, 2026-12-04) Anthropic raises $10B" in p


def test_edgar_rule_triage(monkeypatch):
    from invbot.news import fetch

    sub = {"filings": {"recent": {
        "form": ["8-K", "4", "10-Q", "8-K"], "filingDate": ["2026-12-03", "2026-12-03", "2026-11-20", "2026-10-01"],
        "accessionNumber": ["0001-26-1", "0001-26-2", "0001-26-3", "0001-26-4"],
        "primaryDocument": ["a.htm", "b.xml", "c.htm", "d.htm"], "items": ["5.02,9.01", "", "", "2.02"],
        "acceptanceDateTime": ["2026-12-03T21:05:00.000Z", None, None, None],
        "primaryDocDescription": ["8-K", "", "", ""]}}}

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return sub

    monkeypatch.setattr(fetch, "sec_client", lambda: type("C", (), {"get": lambda self, url: R()})())
    out = fetch.edgar_filings(NVDA, since=datetime(2026, 12, 2, tzinfo=UTC))
    assert len(out) == 1
    f = out[0]
    assert f.materiality == 2 and f.summary == "Filed 8-K items 5.02, 9.01 — executive/director change"
    assert f.url == "https://www.sec.gov/Archives/edgar/data/1045810/0001261/a.htm"
    assert f.published == "2026-12-03T21:05:00+00:00"
