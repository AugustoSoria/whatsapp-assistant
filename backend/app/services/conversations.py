"""Everything that reads or writes conversations and messages."""

from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.channels.base import InboundMessage
from app.db.models import Conversation, Message, utcnow

_STATUS_ORDER = {"sent": 1, "delivered": 2, "read": 3}


def find_by_key(session: Session, channel: str, user_key: str | None) -> Conversation | None:
    if not user_key:
        return None
    return session.scalar(
        select(Conversation).where(Conversation.channel == channel, Conversation.user_key == user_key)
    )


def _find_by_phone(session: Session, channel: str, phone: str | None) -> Conversation | None:
    if not phone:
        return None
    return session.scalar(select(Conversation).where(Conversation.channel == channel, Conversation.phone == phone))


def _get_or_create(session: Session, message: InboundMessage) -> Conversation:
    by_key = find_by_key(session, message.channel, message.user_key)
    by_phone = _find_by_phone(session, message.channel, message.phone)

    if by_phone and message.user_key and by_phone.user_key not in (None, message.user_key):
        # The number now belongs to someone else, who must not inherit the previous owner's conversation.
        by_phone.phone = None
        session.flush()
        by_phone = None
    elif by_key and by_phone and by_key is not by_phone:
        # Same person, first seen by phone only and later by user ID only: keep a single history.
        session.execute(
            update(Message).where(Message.conversation_id == by_phone.id).values(conversation_id=by_key.id)
        )
        session.delete(by_phone)
        session.flush()

    conversation = by_key or by_phone
    if conversation is None:
        conversation = Conversation(channel=message.channel)
        session.add(conversation)
    conversation.user_key = message.user_key or conversation.user_key
    conversation.phone = message.phone or conversation.phone
    if message.display_name:
        conversation.display_name = message.display_name[:120]
    conversation.last_activity_at = utcnow()
    session.flush()
    return conversation


def store_inbound(session: Session, message: InboundMessage) -> int | None:
    """Saves the message as pending work. Returns its ID, or None if it had already been received."""
    if message.external_id is not None:
        duplicate = select(Message.id).where(
            Message.channel == message.channel, Message.external_id == message.external_id
        )
        if session.scalar(duplicate) is not None:
            return None
    conversation = _get_or_create(session, message)
    # The unique constraint is what guarantees it; the check above only avoids touching the conversation.
    return session.scalar(
        insert(Message)
        .values(
            conversation_id=conversation.id,
            channel=message.channel,
            external_id=message.external_id,
            role="user",
            kind=message.kind,
            text=message.text,
            sent_at=message.sent_at,
        )
        .on_conflict_do_nothing(index_elements=["channel", "external_id"])
        .returning(Message.id)
    )


def apply_delivery_status(session: Session, channel: str, external_id: str, status: str, error: str | None) -> None:
    """Statuses can arrive late or out of order: a message never goes back from "read" to "delivered"."""
    message = session.scalar(
        select(Message).where(
            Message.channel == channel, Message.external_id == external_id, Message.role == "assistant"
        )
    )
    if message is None:
        return
    current = _STATUS_ORDER.get(message.status, 0)
    if status == "failed" and current < _STATUS_ORDER["delivered"]:
        message.status, message.error = "failed", (error or "Delivery failed")[:300]
    elif _STATUS_ORDER.get(status, 0) > current:
        message.status = status


def change_user_key(session: Session, channel: str, old: str, new: str) -> None:
    """WhatsApp gives some users a new ID, for example when they change their number."""
    conversation = find_by_key(session, channel, old)
    if conversation and not find_by_key(session, channel, new):
        conversation.user_key = new
        session.flush()


def reactivate(session: Session, conversation_id: int) -> bool:
    """Gives the conversation back to the assistant after a handover. False if it was not handed over."""
    conversation = session.get(Conversation, conversation_id)
    if conversation is None or conversation.status != "human":
        return False
    conversation.status, conversation.handoff_reason, conversation.handoff_at = "bot", None, None
    return True
