"""WhatsApp through Twilio: signature check, webhook parsing, and sending. Works with the Twilio Sandbox."""

import logging
from datetime import datetime, timezone

from twilio.base.exceptions import TwilioException, TwilioRestException
from twilio.request_validator import RequestValidator
from twilio.rest import Client

from app.channels.base import InboundMessage, PermanentSendError, Recipient, TemporarySendError

logger = logging.getLogger(__name__)

CHANNEL = "twilio"
MAX_TEXT_LENGTH = 1600  # Twilio's limit for a message body

# https://www.twilio.com/docs/api/errors
_RETRYABLE_CODES = {20429, 63018}  # too many requests; channel rate limit
_AUTH_CODES = {20003}


def valid_signature(url: str, params: dict[str, str], signature: str | None, auth_token: str) -> bool:
    """
    X-Twilio-Signature signs the public URL Twilio called plus every form field. Behind a tunnel or proxy the
    server sees another URL, so `url` must be the one configured in Twilio, not the request's.
    Twilio asks to use its validator instead of writing one.
    """
    if not auth_token or not url or not signature:
        return False
    return RequestValidator(auth_token).validate(url, params, signature)


def _phone(params: dict[str, str]) -> str | None:
    """Digits only, like WhatsApp's own wa_id: "whatsapp:+5491122223333" -> "5491122223333"."""
    if wa_id := params.get("WaId"):
        return wa_id
    sender = params.get("From", "")
    return sender.removeprefix("whatsapp:").removeprefix("+") or None


def _kind(params: dict[str, str]) -> str:
    """"text", or what the user sent instead (audio, image...), which the assistant cannot read."""
    if int(params.get("NumMedia") or 0) > 0:
        content_type = params.get("MediaContentType0", "")
        major = content_type.split("/")[0]
        return major if major in ("audio", "image", "video") else "document"
    if params.get("Latitude"):
        return "location"
    return "text" if (params.get("Body") or params.get("ButtonText")) else "unsupported"


def parse_inbound(params: dict[str, str], whatsapp_from: str) -> InboundMessage | None:
    """None for anything that is not a message to our number."""
    if params.get("To") != whatsapp_from or not params.get("MessageSid"):
        logger.warning("Ignoring a Twilio webhook for another number or without a message ID")
        return None
    phone = _phone(params)
    if not phone:
        return None
    kind = _kind(params)
    text = params.get("Body") or params.get("ButtonText") or ""
    return InboundMessage(
        channel=CHANNEL,
        external_id=params["MessageSid"],
        user_key=None,
        phone=phone,
        text=text if kind == "text" else f"[{kind}]",
        kind=kind,
        # Twilio sends no timestamp: the message is as old as the request.
        sent_at=datetime.now(timezone.utc),
        display_name=params.get("ProfileName") or None,
    )


def delivery_status(params: dict[str, str]) -> tuple[str, str, str | None] | None:
    """(message ID, status, error) for the statuses we track, or None for queued/sending and the like."""
    status = params.get("MessageStatus")
    sid = params.get("MessageSid")
    if not sid or status not in ("sent", "delivered", "read", "failed", "undelivered"):
        return None
    if status in ("failed", "undelivered"):
        return sid, "failed", f"Twilio error {params.get('ErrorCode') or 'unknown'}"
    return sid, status, None


class TwilioChannel:
    name = CHANNEL

    def __init__(
        self, account_sid: str, auth_token: str, whatsapp_from: str, status_callback_url: str | None,
        client: Client | None = None,
    ) -> None:
        self._client = client or Client(account_sid, auth_token)
        self._from = whatsapp_from
        self._status_callback_url = status_callback_url

    def send_text(self, recipient: Recipient, text: str) -> str | None:
        if not recipient.phone:
            raise PermanentSendError("Twilio needs the user's phone number")
        kwargs = {"status_callback": self._status_callback_url} if self._status_callback_url else {}
        try:
            message = self._client.messages.create(
                from_=self._from, to=f"whatsapp:+{recipient.phone}", body=text[:MAX_TEXT_LENGTH], **kwargs
            )
        except TwilioRestException as exc:
            detail = f"Twilio error {exc.code}: {exc.msg}"
            if exc.code in _AUTH_CODES or exc.status == 401:
                logger.critical("Twilio rejected TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN. Check them in .env.")
                raise PermanentSendError(detail) from exc
            if exc.code in _RETRYABLE_CODES or exc.status == 429 or exc.status >= 500:
                raise TemporarySendError(detail) from exc
            raise PermanentSendError(detail) from exc
        except (TwilioException, OSError) as exc:  # network problems
            raise TemporarySendError(f"{type(exc).__name__}: {exc}") from exc
        return message.sid

    def show_typing(self, external_id: str) -> None:
        # Twilio's typing indicator is in public beta and needs an API key: not used for now.
        pass
