import logging
from urllib.parse import parse_qsl

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.channels import twilio
from app.config import get_settings
from app.db.session import Database
from app.services import conversations

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks/twilio", tags=["twilio"])

MAX_BODY_BYTES = 64 * 1024
# An empty TwiML document: "received, and do not reply anything yourself". The assistant answers later.
EMPTY_TWIML = '<?xml version="1.0" encoding="UTF-8"?><Response></Response>'


async def _signed_form(request: Request, url: str) -> dict[str, str]:
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Payload too large")
    try:
        params = dict(parse_qsl(body.decode(), keep_blank_values=True, strict_parsing=bool(body)))
    except (UnicodeDecodeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid form")
    settings = get_settings()
    signature = request.headers.get("X-Twilio-Signature")
    if not twilio.valid_signature(url, params, signature, settings.twilio_auth_token):
        if signature:
            logger.warning(
                "Rejected a Twilio webhook with an invalid signature. If it came from Twilio, check that "
                "TWILIO_WEBHOOK_URL (%s) is exactly the URL set in Twilio and TWILIO_AUTH_TOKEN is current.", url
            )
        raise HTTPException(status_code=403, detail="Invalid signature")
    return params


@router.post("")
async def receive(request: Request) -> Response:
    """Saves the message and answers right away; if saving fails, the error makes Twilio report it."""
    settings = get_settings()
    params = await _signed_form(request, settings.twilio_webhook_url)
    message = twilio.parse_inbound(params, settings.twilio_whatsapp_from)
    if message is not None:
        await run_in_threadpool(_store, request.app.state.database, message)
        request.app.state.worker.wake()
    return Response(EMPTY_TWIML, media_type="text/xml")


@router.post("/status", status_code=204)
async def status(request: Request) -> None:
    """Delivery updates for the replies we sent (sent, delivered, read, failed)."""
    params = await _signed_form(request, status_callback_url())
    if update := twilio.delivery_status(params):
        sid, value, error = update
        await run_in_threadpool(_update_status, request.app.state.database, sid, value, error)


def status_callback_url() -> str:
    return f"{get_settings().twilio_webhook_url.rstrip('/')}/status"


def _store(database: Database, message) -> None:
    with database.write() as session:
        conversations.store_inbound(session, message)


def _update_status(database: Database, sid: str, value: str, error: str | None) -> None:
    with database.write() as session:
        conversations.apply_delivery_status(session, twilio.CHANNEL, sid, value, error)
