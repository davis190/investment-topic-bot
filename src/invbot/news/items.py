"""News item + dedupe helpers."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import asdict, dataclass, field

STOP = {"the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "with", "as", "at", "by", "is", "its",
        "it", "from", "after", "over", "says", "say", "new", "inc", "corp", "co", "ltd"}


@dataclass
class Item:
    id: str
    watch_id: str
    source: str
    title: str
    text: str
    url: str | None
    published: str                 # ISO UTC
    kind: str = "news"             # news | filing
    about: str | None = None       # company | competitor | unrelated
    subject: str | None = None     # competitor name when about == competitor
    event: str | None = None
    materiality: int = 0
    direction: str | None = None   # helps | hurts | neutral | unclear (vs thesis / position)
    summary: str = ""
    importance: int = 0
    triaged_by: str | None = None  # model id | "rule"
    collected: str | None = None   # ISO UTC — when we picked it up (digests select on this)
    story: str | None = None       # story id: first item's id; repeats/new developments carry the original's
    repeat: bool = False           # same story as one already known, nothing materially new → no alert/digest
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def item_id(*parts: str | None) -> str:
    return hashlib.sha1("|".join(p or "" for p in parts).encode()).hexdigest()[:16]


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def strip_publisher(title: str) -> str:
    """Google News titles end with ' - Publisher'."""
    return re.sub(r"\s+[-–|]\s+[^-–|]{2,60}$", "", title).strip()


def title_tokens(title: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9$%.]+", strip_publisher(title).lower())
    return frozenset(w.strip(".") for w in words if w.strip(".") and w not in STOP)


def similar(a: frozenset[str], b: frozenset[str], threshold: float = 0.6) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= threshold


def cluster(items: list[Item], known_titles: list[frozenset[str]] = ()) -> list[Item]:
    """Drop items whose title matches one already kept (this run or recent runs). Keeps the first seen,
    so pass items newest-first and better sources first."""
    seen = list(known_titles)
    out = []
    for it in items:
        toks = title_tokens(it.title)
        if any(similar(toks, s) for s in seen):
            continue
        seen.append(toks)
        out.append(it)
    return out
