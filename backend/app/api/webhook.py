import json
import logging
import secrets

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from app.channels import whatsapp
from app.config import get_settings
from app.db.session import Database
from app.services import conversations

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks/whatsapp", tags=["whatsapp"])

MAX_BODY_BYTES = 3 * 1024 * 1024  # the maximum Meta documents


@router.get("", response_class=PlainTextResponse)
def verify(
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
) -> str:
    """Meta calls this once, when the webhook is configured."""
    expected = get_settings().whatsapp_verify_token
    if mode != "subscribe" or not expected or not secrets.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status_code=403, detail="Verification failed")
    return challenge


async def _read_body(request: Request) -> bytes:
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > MAX_BODY_BYTES:
            raise HTTPException(status_code=413, detail="Payload too large")
    return bytes(body)


@router.post("")
async def receive(request: Request) -> dict[str, str]:
    """
    Checks the signature, saves the messages and returns. The assistant answers later, in the background.
    If saving fails it returns an error on purpose, so Meta sends the webhook again.
    """
    settings = get_settings()
    body = await _read_body(request)
    if not whatsapp.valid_signature(body, request.headers.get("X-Hub-Signature-256"), settings.whatsapp_app_secret):
        raise HTTPException(status_code=403, detail="Invalid signature")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid payload")

    events = whatsapp.parse_webhook(payload, settings.whatsapp_phone_number_id)
    await run_in_threadpool(_store, request.app.state.database, events)
    if events.messages:
        request.app.state.worker.wake()
    return {"status": "ok"}


def _store(database: Database, events: whatsapp.WebhookEvents) -> None:
    with database.write() as session:
        for change in events.key_changes:
            conversations.change_user_key(session, whatsapp.CHANNEL, change.old, change.new)
        for message in events.messages:
            if conversations.store_inbound(session, message) is None:
                logger.info("Duplicate WhatsApp message ignored")
        for s in events.statuses:
            conversations.apply_delivery_status(session, whatsapp.CHANNEL, s.external_id, s.status, s.error)
