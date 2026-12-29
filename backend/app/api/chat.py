import secrets
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Cookie, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, StringConstraints
from sqlalchemy import select

from app.api.deps import VISITOR_COOKIE
from app.channels.base import InboundMessage
from app.config import get_settings
from app.db.models import Message, utcnow
from app.db.session import Database
from app.services import conversations
from app.services.limits import client_ip, enforce

router = APIRouter(prefix="/api/chat", tags=["web chat"])

COOKIE = VISITOR_COOKIE  # also read by the panel, to show the visitor their own conversation
COOKIE_MAX_AGE = 24 * 3600
SessionCookie = Annotated[str | None, Cookie(alias=COOKIE)]


class NewMessage(BaseModel):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=get_settings().max_message_chars)
    ]


class ChatMessage(BaseModel):
    id: int
    role: Literal["user", "assistant", "staff"]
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
    settings = get_settings()
    ip = client_ip(request)
    enforce(f"chat-minute:{ip}", settings.chat_messages_per_minute, 60)
    enforce(f"chat-hour:{ip}", settings.chat_messages_per_hour_per_ip, 3600)
    database = request.app.state.database
    # The session is settled first, so a new visitor's first message counts towards their limit too.
    token = await run_in_threadpool(_session_token, database, token)
    enforce(f"chat-session:{token}", settings.chat_messages_per_hour_per_session, 3600)
    message_id = await run_in_threadpool(_save, database, body.text, token)
    request.app.state.worker.wake()
    # The token is all that gives access to the chat, so the page's scripts cannot read it.
    response.set_cookie(
        COOKIE, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", secure=get_settings().cookie_secure
    )
    return {"id": message_id}


def _session_token(database: Database, token: str | None) -> str:
    """The visitor's token if it belongs to a conversation, or a new one: never one the server did not issue."""
    with database.read() as session:
        if conversations.find_by_key(session, "web", token) is not None:
            return token
    return secrets.token_urlsafe(32)


def _save(database: Database, text: str, token: str) -> int:
    with database.write() as session:
        return conversations.store_inbound(
            session,
            InboundMessage(channel="web", external_id=None, user_key=token, phone=None, text=text, sent_at=utcnow()),
        )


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
        # Pending messages from before a handover still get the assistant's last reply; later ones do not.
        typing=any(
            m.role == "user"
            and m.status == "pending"
            and (conversation.status == "bot" or (conversation.handoff_at and m.sent_at <= conversation.handoff_at))
            for m in rows
        ),
        handed_off=conversation.status == "human",
    )


@router.post("/reset", status_code=204)
def reset(response: Response) -> None:
    """Starts over with a new, empty conversation."""
    response.delete_cookie(COOKIE)
