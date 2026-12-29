"""WhatsApp Cloud API (Meta): signature check, webhook parsing, and sending."""

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx

from app.channels.base import InboundMessage, PermanentSendError, Recipient, TemporarySendError

logger = logging.getLogger(__name__)

CHANNEL = "whatsapp"
MAX_TEXT_LENGTH = 4096

# https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes
_RETRYABLE_CODES = {4, 80007, 130429, 131056, 131000, 131016}
_AUTH_CODES = {0, 190}

# Not something the user wrote to us, so they get no reply.
_IGNORED_TYPES = {"reaction", "system"}


def valid_signature(body: bytes, header: str | None, app_secret: str) -> bool:
    """X-Hub-Signature-256 is the HMAC-SHA256 of the exact bytes received, with the app secret as the key."""
    if not app_secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(app_secret.encode(), body, hashlib.sha256).hexdigest()
    # Compared as bytes: compare_digest raises on non-ASCII strings, and the header comes from outside.
    return hmac.compare_digest(expected.encode(), header.removeprefix("sha256=").encode())


@dataclass(frozen=True)
class DeliveryStatus:
    external_id: str
    status: str
    error: str | None = None


@dataclass(frozen=True)
class UserKeyChange:
    old: str
    new: str


@dataclass
class WebhookEvents:
    messages: list[InboundMessage]
    statuses: list[DeliveryStatus]
    key_changes: list[UserKeyChange]


def _text_of(message: dict) -> str | None:
    kind = message["type"]
    if kind == "text":
        return message["text"]["body"]
    if kind == "button":
        return message["button"]["text"]
    if kind == "interactive":
        interactive = message["interactive"]
        return interactive.get(interactive.get("type"), {}).get("title")
    return None


def parse_webhook(payload: dict, phone_number_id: str) -> WebhookEvents:
    events = WebhookEvents([], [], [])
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            if change.get("field") != "messages":
                continue
            if (value.get("metadata") or {}).get("phone_number_id") != phone_number_id:
                logger.warning("Ignoring a webhook for another phone number")
                continue
            contacts = value.get("contacts") or []
            for message in value.get("messages") or []:
                # One odd message must not make Meta resend the whole batch for seven days.
                try:
                    _parse_message(message, contacts, events)
                except (KeyError, TypeError, ValueError, AttributeError):
                    logger.exception("Skipping a WhatsApp message with an unexpected format")
            for status in value.get("statuses") or []:
                if status.get("id") and status.get("status"):
                    errors = status.get("errors") or []
                    detail = f"{errors[0].get('code')}: {errors[0].get('title')}" if errors else None
                    events.statuses.append(DeliveryStatus(status["id"], status["status"], detail))
    return events


def _parse_message(message: dict, contacts: list[dict], events: WebhookEvents) -> None:
    kind = message["type"]
    if kind == "system":
        system = message.get("system") or {}
        if system.get("previous_user_id") and system.get("user_id"):
            events.key_changes.append(UserKeyChange(system["previous_user_id"], system["user_id"]))
    if kind in _IGNORED_TYPES:
        return

    # Since 2026 the phone number may be missing for users with a username; the user ID identifies them.
    phone = message.get("from") or None
    user_key = message.get("from_user_id") or None
    if not phone and not user_key:
        raise ValueError("The message has no sender")
    contact = next(
        (c for c in contacts if (phone and c.get("wa_id") == phone) or (user_key and c.get("user_id") == user_key)),
        {},
    )
    text = _text_of(message)
    events.messages.append(
        InboundMessage(
            channel=CHANNEL,
            external_id=message["id"],
            user_key=user_key or contact.get("user_id"),
            phone=phone,
            text=text if text is not None else f"[{kind}]",
            kind="text" if text is not None else kind[:20],
            sent_at=datetime.fromtimestamp(int(message["timestamp"]), tz=timezone.utc),
            display_name=(contact.get("profile") or {}).get("name"),
        )
    )


class WhatsAppChannel:
    name = CHANNEL

    def __init__(
        self, phone_number_id: str, access_token: str, api_version: str, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._url = f"https://graph.facebook.com/{api_version}/{phone_number_id}/messages"
        self._client = httpx.Client(
            headers={"Authorization": f"Bearer {access_token}"}, timeout=10, transport=transport
        )

    def send_text(self, recipient: Recipient, text: str) -> str | None:
        # The phone number goes in "to"; a business-scoped user ID goes in "recipient".
        target = {"to": recipient.phone} if recipient.phone else {"recipient": recipient.user_key}
        data = self._post(
            {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                **target,
                "type": "text",
                "text": {"preview_url": False, "body": text[:MAX_TEXT_LENGTH]},
            }
        )
        return data["messages"][0]["id"]

    def show_typing(self, external_id: str) -> None:
        try:
            self._post(
                {
                    "messaging_product": "whatsapp",
                    "status": "read",
                    "message_id": external_id,
                    "typing_indicator": {"type": "text"},
                }
            )
        except (TemporarySendError, PermanentSendError) as exc:
            logger.warning("Could not show the typing indicator: %s", exc)

    def _post(self, payload: dict) -> dict:
        try:
            response = self._client.post(self._url, json=payload)
        except httpx.HTTPError as exc:
            raise TemporarySendError(f"{type(exc).__name__}: {exc}") from exc
        if response.is_success:
            return response.json()

        try:
            error = response.json()["error"]
            code = error.get("code")
            detail = f"{error.get('message')} {(error.get('error_data') or {}).get('details', '')}".strip()
        except (ValueError, KeyError, TypeError, AttributeError):
            code, detail = None, f"HTTP {response.status_code}"
        if code in _AUTH_CODES or response.status_code == 401:
            logger.critical(
                "WhatsApp rejected WHATSAPP_ACCESS_TOKEN (expired or revoked). Generate a new one and restart."
            )
            raise PermanentSendError(detail)
        if code in _RETRYABLE_CODES or response.status_code == 429 or response.status_code >= 500:
            raise TemporarySendError(detail)
        raise PermanentSendError(detail)
