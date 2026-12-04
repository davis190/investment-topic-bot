"""SNS → Slack: AWS Budgets notifications and CloudWatch alarms land in the ops channel."""

from __future__ import annotations

import json
import logging

from invbot.slack import api as slack

log = logging.getLogger()
log.setLevel(logging.INFO)


def format_message(subject: str | None, message: str) -> str:
    try:
        alarm = json.loads(message)
    except (json.JSONDecodeError, TypeError):
        alarm = None

    if isinstance(alarm, dict) and "AlarmName" in alarm:
        state = alarm.get("NewStateValue", "?")
        icon = ":white_check_mark:" if state == "OK" else ":rotating_light:"
        ping = "" if state == "OK" else "<!here> "
        return (f"{ping}{icon} *{alarm['AlarmName']}* → `{state}`\n"
                f"{alarm.get('AlarmDescription') or ''}\n_{alarm.get('NewStateReason', '')}_").strip()

    if (subject and "budget" in subject.lower()) or "AWS Budget" in message:
        return f"<!here> :moneybag: *{subject or 'AWS Budget notification'}*\n```{message.strip()[:2500]}```"

    return f":information_source: *{subject or 'AWS notification'}*\n```{message.strip()[:2500]}```"


def handler(event, _context):
    for record in event.get("Records", []):
        sns = record.get("Sns", {})
        text = format_message(sns.get("Subject"), sns.get("Message", ""))
        slack.post(slack_channel(), text)   # raise on failure so SNS retries
    return {"ok": True}


def slack_channel() -> str:
    from invbot.settings import get_settings

    return get_settings().ops_channel
