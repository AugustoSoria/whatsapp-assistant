from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class TemporarySendError(Exception):
    """Worth retrying: rate limits, network problems, service outages."""


class PermanentSendError(Exception):
    """Retrying will not help: expired token, recipient not allowed, closed 24-hour window."""


@dataclass(frozen=True)
class InboundMessage:
    """A user's message, the same for every channel. At least one of user_key and phone is set."""

    channel: str
    external_id: str | None
    user_key: str | None
    phone: str | None
    text: str
    sent_at: datetime
    kind: str = "text"
    display_name: str | None = None


@dataclass(frozen=True)
class Recipient:
    user_key: str | None
    phone: str | None


class Channel(Protocol):
    name: str

    def send_text(self, recipient: Recipient, text: str) -> str | None:
        """Sends the text and returns the channel's message ID, if it has one."""

    def show_typing(self, external_id: str) -> None:
        """Best effort: must not raise."""
