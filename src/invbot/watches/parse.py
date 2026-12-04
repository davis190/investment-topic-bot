"""`/inv add` lines → candidate rows (deterministic; screenshots and free text use a model in Phase 1).

  NVDA holding 12 @ 118.40
  AMD watch
  "Scale AI" private scale.com
  Anthropic private https://www.anthropic.com
  nvda, amd, avgo                (comma list → one row each, default relationship)
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

from invbot.watches.model import REL_ALIASES

TICKER_RE = re.compile(r"^\$?[A-Za-z]{1,5}([.-][A-Za-z]{1,2})?$")
DOMAIN_RE = re.compile(r"^(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})(?:/.*)?$", re.IGNORECASE)
NUM = r"\d[\d,]*(?:\.\d+)?"
POSITION_RE = re.compile(rf"({NUM})\s*(?:shares?|sh)?\s*@\s*\$?({NUM})", re.IGNORECASE)


@dataclass
class Row:
    raw: str
    name_tokens: list[str] = field(default_factory=list)
    relationship: str | None = None
    domain: str | None = None
    shares: float | None = None
    cost_basis: float | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def identifier(self) -> str:
        return " ".join(self.name_tokens).strip()

    @property
    def ticker_candidate(self) -> str | None:
        if len(self.name_tokens) == 1 and TICKER_RE.match(self.name_tokens[0]):
            return self.name_tokens[0].lstrip("$").upper()
        return None


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def split_lines(text: str) -> list[str]:
    lines = [ln.strip(" •-*\t") for ln in re.split(r"[\n;]+", text) if ln.strip(" •-*\t")]
    out: list[str] = []
    for ln in lines:
        # "nvda, amd, avgo" (bare tickers only) → one row each
        parts = [p.strip() for p in ln.split(",")]
        if len(parts) > 1 and all(TICKER_RE.match(p) for p in parts):
            out.extend(parts)
        else:
            out.append(ln)
    return out


def parse_line(line: str) -> Row:
    row = Row(raw=line)
    m = POSITION_RE.search(line)
    if m:
        row.shares, row.cost_basis = _num(m.group(1)), _num(m.group(2))
        line = (line[: m.start()] + " " + line[m.end():]).strip()
    try:
        tokens = shlex.split(line)
    except ValueError:
        tokens = line.replace('"', " ").split()
    for tok in tokens:
        low = tok.lower().rstrip(",.")
        if low in REL_ALIASES and row.relationship is None:
            row.relationship = REL_ALIASES[low]
        elif DOMAIN_RE.match(tok) and not tok.isupper():      # "x.ai" is a domain, "BRK.B" a ticker
            row.domain = DOMAIN_RE.match(tok).group(1).lower()
        elif row.relationship is None and row.domain is None:
            row.name_tokens.append(tok)
        else:
            row.errors.append(f"didn't understand `{tok}`")
    if not row.name_tokens:
        row.errors.append("no company name or ticker")
    if row.shares is not None and row.relationship not in (None, "holding"):
        row.errors.append("a position (shares @ price) only makes sense for a holding")
    if row.shares is not None and row.relationship is None:
        row.relationship = "holding"
    return row


def parse_add(text: str) -> list[Row]:
    return [parse_line(ln) for ln in split_lines(text)]
