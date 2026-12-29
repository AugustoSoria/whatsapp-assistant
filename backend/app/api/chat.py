import secrets
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.channels.base import InboundMessage
from app.config import get_settings
from app.db.models import Message, utcnow
from app.db.session import Database
from app.services import conversations

router = APIRouter(prefix="/api/chat", tags=["web chat"])

COOKIE = "session"
COOKIE_MAX_AGE = 24 * 3600
SessionCookie = Annotated[str | None, Cookie(alias=COOKIE)]


class NewMessage(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=get_settings().max_message_chars)
    ]


class ChatMessage(BaseModel):
    id: int
    role: Literal["user", "assistant"]
    text: str
    sent_at: datetime


class ChatState(BaseModel):
    messages: list[ChatMessage]
    typing: bool
    handed_off: bool = False


@router.post("/messages", status_code=202)
async def send_message(
    body: NewMessage, request: Request, response: Response, token: SessionCookie = None
) -> dict[str, int]:
    """Same path as WhatsApp: save the message and let the worker answer it."""
    message_id, token = await run_in_threadpool(_save, request.app.state.database, body.text, token)
    request.app.state.worker.wake()
    # The token is all that gives access to the chat, so the page's scripts cannot read it.
    response.set_cookie(
        COOKIE, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", secure=get_settings().cookie_secure
    )
    return {"id": message_id}


def _save(database: Database, text: str, token: str | None) -> tuple[int, str]:
    with database.write() as session:
        if conversations.find_by_key(session, "web", token) is None:
            token = secrets.token_urlsafe(32)  # never adopt a token the server did not issue
        message_id = conversations.store_inbound(
            session,
            InboundMessage(channel="web", external_id=None, user_key=token, phone=None, text=text, sent_at=utcnow()),
        )
        return message_id, token


@router.get("/messages")
def get_messages(request: Request, after: int = 0, token: SessionCookie = None) -> ChatState:
    with request.app.state.database.read() as session:
        conversation = conversations.find_by_key(session, "web", token)
        if conversation is None:
            return ChatState(messages=[], typing=False)
        rows = session.scalars(
            select(Message).where(Message.conversation_id == conversation.id).order_by(Message.id)
        ).all()
    return ChatState(
        messages=[ChatMessage(id=m.id, role=m.role, text=m.text, sent_at=m.sent_at) for m in rows if m.id > after],
        typing=conversation.status == "bot" and any(m.role == "user" and m.status == "pending" for m in rows),
        handed_off=conversation.status == "human",
    )


@router.post("/reset", status_code=204)
def reset(response: Response) -> None:
    """Starts over with a new, empty conversation."""
    response.delete_cookie(COOKIE)
