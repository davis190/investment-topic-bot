"""Normalize model output to Slack mrkdwn (models drift into GitHub Markdown)."""

from __future__ import annotations

import re

_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
_HEADER = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
_LINK = re.compile(r"(?<!<)\[([^\]]+)\]\((https?://[^)\s]+)\)")
# Model narration before the real answer ("Here's everything I need. Writing the brief now.")
_NARRATION = re.compile(r"\A(?:(?:here'?s|here is|let me|i'll|i will|i have|i've|writing|now|ok(?:ay)?|got it|"
                        r"alright|great|perfect|confirmed)\b[^\n]{0,160}\n+)+", re.IGNORECASE)
_RULE = re.compile(r"^[ \t]*(-{3,}|\*{3,}|_{3,})[ \t]*$\n?", re.MULTILINE)


def to_mrkdwn(text: str) -> str:
    if not text:
        return text
    stripped = _NARRATION.sub("", text.lstrip(), count=1)
    text = stripped if stripped.strip() else text      # never strip everything
    text = _BOLD.sub(r"*\1*", text)
    text = _HEADER.sub(r"*\1*", text)
    text = _LINK.sub(r"<\2|\1>", text)
    text = _RULE.sub("", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
