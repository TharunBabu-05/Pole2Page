"""Sending the page. SnsNotifier for AWS, ConsoleNotifier for the simulator and the tests."""

import re
from dataclasses import dataclass, field
from typing import Protocol

SAFETY_FOOTER = "SAFETY: treat every conductor as live until the control room confirms isolation."


@dataclass
class Page:
    incident_id: str
    feeder: str
    severity: str
    subject: str
    body: str
    tier: str  # rules, agent, or one of the fallback tiers


class Notifier(Protocol):
    def send(self, page: Page) -> str: ...


def clean_subject(subject: str) -> str:
    """SNS subjects are one line of printable ASCII, at most 100 characters."""
    return re.sub(r"[^\x20-\x7E]", "?", subject).strip()[:100]


@dataclass
class ConsoleNotifier:
    sent: list[Page] = field(default_factory=list)
    fail_next: int = 0

    def send(self, page: Page) -> str:
        if self.fail_next > 0:
            self.fail_next -= 1
            raise RuntimeError("the notification service is unavailable")
        self.sent.append(page)
        return f"console-{len(self.sent)}"


class SnsNotifier:
    def __init__(self, client, topic_arn: str) -> None:
        self.client, self.topic_arn = client, topic_arn

    def send(self, page: Page) -> str:
        out = self.client.publish(
            TopicArn=self.topic_arn, Subject=clean_subject(page.subject), Message=page.body,
            MessageAttributes={
                "severity": {"DataType": "String", "StringValue": page.severity},
                "feeder": {"DataType": "String", "StringValue": page.feeder},
                "tier": {"DataType": "String", "StringValue": page.tier},
            })
        return out["MessageId"]
