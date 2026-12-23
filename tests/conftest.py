import os

import pytest

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("INVBOT_SLACK_SIGNING_SECRET", "test-secret")
os.environ["APPHUB_USAGE"] = "off"      # no App Hub events from tests

TICKERS = {
    "NVDA": {"ticker": "NVDA", "cik": "0001045810", "name": "NVIDIA CORP"},
    "AMD": {"ticker": "AMD", "cik": "0000002488", "name": "ADVANCED MICRO DEVICES INC"},
    "BRK-B": {"ticker": "BRK-B", "cik": "0001067983", "name": "BERKSHIRE HATHAWAY INC"},
}


class MemoryBackend:
    def __init__(self):
        self.rows = {}

    def put(self, pk, sk, item, ttl_seconds=None):
        self.rows[(pk, sk)] = {**item, "sk": sk}

    def get(self, pk, sk):
        row = self.rows.get((pk, sk))
        return None if row is None else {k: v for k, v in row.items() if k != "sk"}

    def delete(self, pk, sk):
        self.rows.pop((pk, sk), None)

    def query(self, pk):
        return [dict(v) for (p, _), v in self.rows.items() if p == pk]


@pytest.fixture
def cmds():
    from invbot.commands import Commands
    from invbot.watches.registry import Registry

    return Commands(Registry(MemoryBackend()), tickers=lambda: TICKERS)
