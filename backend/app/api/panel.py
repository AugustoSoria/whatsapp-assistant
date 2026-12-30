"""The clinic's panel: conversations, appointments, contacts and handovers. Every query goes through Viewer."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select

from app.api.deps import DatabaseDep, ViewerDep, get_visible_conversation
from app.config import get_settings
from app.db.models import Appointment, Contact, Conversation, Message, utcnow
from app.services import conversations, demo_data, schedule
from app.services.limits import client_ip, enforce
from app.services.schedule import DENTISTS, SERVICES

router = APIRouter(prefix="/api/panel", tags=["panel"])


class ConversationSummary(BaseModel):
    id: int
    channel: Literal["whatsapp", "twilio", "web", "demo"] | str
    name: str
    phone: str | None
    status: Literal["bot", "human"] | str
    handoff_reason: str | None
    last_message: str | None
    last_activity_at: datetime
    is_own: bool
    can_act: bool


class PanelMessage(BaseModel):
    id: int
    role: str
    text: str
    status: str
    error: str | None
    sent_at: datetime


class AppointmentRow(BaseModel):
    id: int | None
    starts_at: datetime
    ends_at: datetime
    service: str
    dentist: str
    patient_name: str
    source: Literal["whatsapp", "web", "fictional"]
    is_own: bool


class ContactRow(BaseModel):
    conversation_id: int
    name: str | None
    phone: str | None
    reason: str | None
    updated_at: datetime
    is_own: bool


class Reply(BaseModel):
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


def _label(conversation: Conversation, own_id: int | None) -> str:
    if conversation.id == own_id:
        return "You (this browser)"
    if conversation.display_name:
        return conversation.display_name
    return {"web": f"Web visitor #{conversation.id}"}.get(conversation.channel, conversation.phone or f"#{conversation.id}")


@router.get("/conversations")
def list_conversations(viewer: ViewerDep, db: DatabaseDep) -> list[ConversationSummary]:
    with db.read() as session:
        last_ids = (
            select(Message.conversation_id, func.max(Message.id).label("last_id"))
            .group_by(Message.conversation_id)
            .subquery()
        )
        rows = session.execute(
            select(Conversation, Message.text)
            .outerjoin(last_ids, last_ids.c.conversation_id == Conversation.id)
            .outerjoin(Message, Message.id == last_ids.c.last_id)
            .where(viewer.visible())
            .order_by(Conversation.last_activity_at.desc())
            .limit(200)
        ).all()
    return [
        ConversationSummary(
            id=c.id, channel=c.channel, name=_label(c, viewer.own_conversation_id),
            phone=c.phone if c.channel != "web" else None, status=c.status, handoff_reason=c.handoff_reason,
            last_message=text, last_activity_at=c.last_activity_at, is_own=c.id == viewer.own_conversation_id,
            can_act=viewer.can_act_on(c),
        )
        for c, text in rows
    ]


@router.get("/conversations/{conversation_id}/messages")
def list_messages(
    db: DatabaseDep, conversation: Annotated[Conversation, Depends(get_visible_conversation)]
) -> list[PanelMessage]:
    with db.read() as session:
        rows = session.scalars(
            select(Message).where(Message.conversation_id == conversation.id).order_by(Message.id)
        ).all()
    return [PanelMessage(id=m.id, role=m.role, text=m.text, status=m.status, error=m.error, sent_at=m.sent_at) for m in rows]


def _require_action(viewer, conversation: Conversation, request: Request) -> None:
    if not viewer.can_act_on(conversation):
        raise HTTPException(status_code=403, detail="This conversation is read-only for you.")
    enforce(f"panel:{client_ip(request)}", get_settings().panel_actions_per_hour_per_ip, 3600)


@router.post("/conversations/{conversation_id}/reply", status_code=202)
def reply(
    body: Reply,
    request: Request,
    viewer: ViewerDep,
    db: DatabaseDep,
    conversation: Annotated[Conversation, Depends(get_visible_conversation)],
) -> dict[str, int]:
    """A person of the clinic writes. That takes the conversation over: the assistant stops replying."""
    _require_action(viewer, conversation, request)
    with db.write() as session:
        row = session.get(Conversation, conversation.id)
        if row.status != "human":
            row.status, row.handoff_reason, row.handoff_at = "human", "The team took over from the panel", utcnow()
        row.last_activity_at = utcnow()
        message = Message(conversation_id=row.id, channel=row.channel, role="staff", text=body.text)
        session.add(message)
        session.flush()
        message_id = message.id
    request.app.state.worker.wake()
    return {"id": message_id}


@router.post("/conversations/{conversation_id}/reactivate", status_code=204)
def reactivate(
    request: Request,
    viewer: ViewerDep,
    db: DatabaseDep,
    conversation: Annotated[Conversation, Depends(get_visible_conversation)],
) -> None:
    """Gives the conversation back to the assistant."""
    _require_action(viewer, conversation, request)
    with db.write() as session:
        if not conversations.reactivate(session, conversation.id):
            raise HTTPException(status_code=409, detail="The assistant is already answering this conversation.")


@router.get("/appointments")
def list_appointments(viewer: ViewerDep, db: DatabaseDep) -> list[AppointmentRow]:
    now = utcnow()
    with db.read() as session:
        query = (
            select(Appointment, Conversation.channel)
            .join(Conversation)
            .where(Appointment.status == "booked", Appointment.ends_at > now, viewer.visible())
            .order_by(Appointment.starts_at)
        )
        real = session.execute(query).all()
    rows = [
        AppointmentRow(
            id=a.id, starts_at=a.starts_at, ends_at=a.ends_at, service=SERVICES[a.service].name,
            dentist=DENTISTS[a.dentist].name, patient_name=a.patient_name,
            source="whatsapp" if channel in ("whatsapp", "twilio") else "web",
            is_own=a.conversation_id == viewer.own_conversation_id,
        )
        for a, channel in real
    ]
    today = now.astimezone(schedule.timezone()).date()
    rows += [
        AppointmentRow(
            id=None, starts_at=f.starts_at, ends_at=f.ends_at, service=SERVICES[f.service].name,
            dentist=DENTISTS[f.dentist].name, patient_name=f.patient_name, source="fictional", is_own=False,
        )
        for f in demo_data.appointments(today, 7, now)
    ]
    return sorted(rows, key=lambda r: r.starts_at)


@router.get("/contacts")
def list_contacts(viewer: ViewerDep, db: DatabaseDep) -> list[ContactRow]:
    with db.read() as session:
        rows = session.scalars(
            select(Contact).join(Conversation).where(viewer.visible()).order_by(Contact.updated_at.desc())
        ).all()
    return [
        ContactRow(conversation_id=c.conversation_id, name=c.name, phone=c.phone, reason=c.reason,
                   updated_at=c.updated_at, is_own=c.conversation_id == viewer.own_conversation_id)
        for c in rows
    ]
