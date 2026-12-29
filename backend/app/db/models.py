from datetime import date, datetime, timezone

from sqlalchemy import Date, DateTime, ForeignKey, Index, String, Text, TypeDecorator, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UtcDateTime(TypeDecorator):
    """SQLite drops the time zone. This stores UTC and always gives back aware datetimes."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("Naive datetimes are not allowed")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        return value.replace(tzinfo=timezone.utc) if value else None


class Base(DeclarativeBase):
    pass


class Conversation(Base):
    __tablename__ = "conversations"
    # Both identifiers are unique on their own: a WhatsApp webhook may bring the business-scoped
    # user ID, the phone number, or both.
    __table_args__ = (UniqueConstraint("channel", "user_key"), UniqueConstraint("channel", "phone"))

    id: Mapped[int] = mapped_column(primary_key=True)
    channel: Mapped[str] = mapped_column(String(20))
    # WhatsApp: business-scoped user ID. Web: random token from the session cookie.
    user_key: Mapped[str | None] = mapped_column(String(160))
    phone: Mapped[str | None] = mapped_column(String(32))
    display_name: Mapped[str | None] = mapped_column(String(120))
    language: Mapped[str | None] = mapped_column(String(2))
    # "bot", or "human" after a handover: the assistant stays quiet until someone reactivates it.
    status: Mapped[str] = mapped_column(String(10), default="bot")
    handoff_reason: Mapped[str | None] = mapped_column(String(200))
    handoff_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    last_activity_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Message(Base):
    """
    A chat message, and also the work queue: `status` says what is left to do with it.

    Incoming (role "user"):                 pending -> done | expired
    Outgoing (role "assistant" or "staff"): pending -> sent -> delivered -> read | failed

    "staff" is a person of the clinic replying from the panel.
    """

    __tablename__ = "messages"
    __table_args__ = (
        # What stops a webhook that Meta delivers twice from being answered twice.
        UniqueConstraint("channel", "external_id"),
        Index("ix_messages_conversation", "conversation_id", "id"),
        Index("ix_messages_queue", "status", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str | None] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(10))
    # "text", or the type of an incoming message the assistant cannot read (audio, image...).
    kind: Mapped[str] = mapped_column(String(20), default="text")
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="pending")
    attempts: Mapped[int] = mapped_column(default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    error: Mapped[str | None] = mapped_column(String(300))
    sent_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (Index("ix_appointments_owner", "conversation_id", "starts_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # WhatsApp shares one calendar ("live"). Each web visitor gets their own, so nobody fills another's.
    calendar: Mapped[str] = mapped_column(String(60))
    # The owner: only this conversation can see or cancel the appointment.
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    dentist: Mapped[str] = mapped_column(String(20))
    service: Mapped[str] = mapped_column(String(30))
    starts_at: Mapped[datetime] = mapped_column(UtcDateTime)
    ends_at: Mapped[datetime] = mapped_column(UtcDateTime)
    patient_name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(10), default="booked")  # booked | cancelled
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class AppointmentSlot(Base):
    """
    One row per 30-minute block an appointment takes. The unique constraint is what makes a double booking
    impossible, also between appointments of different lengths and under concurrent requests.
    """

    __tablename__ = "appointment_slots"
    __table_args__ = (UniqueConstraint("calendar", "dentist", "slot_start"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    appointment_id: Mapped[int] = mapped_column(ForeignKey("appointments.id", ondelete="CASCADE"))
    calendar: Mapped[str] = mapped_column(String(60))
    dentist: Mapped[str] = mapped_column(String(20))
    slot_start: Mapped[datetime] = mapped_column(UtcDateTime)


class Contact(Base):
    __tablename__ = "contacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), unique=True)
    name: Mapped[str | None] = mapped_column(String(80))
    phone: Mapped[str | None] = mapped_column(String(32))
    reason: Mapped[str | None] = mapped_column(String(200))
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class PendingAction(Base):
    """A booking or cancellation the model proposed, waiting for the patient's confirmation."""

    __tablename__ = "pending_actions"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10))  # book | cancel
    data: Mapped[str] = mapped_column(Text)  # JSON
    # The patient's last message when it was proposed: confirming needs a newer one.
    proposed_in_turn: Mapped[int]
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | done | replaced


class LlmUsage(Base):
    """Tokens spent per day (UTC), for the daily cap."""

    __tablename__ = "llm_usage"

    day: Mapped[date] = mapped_column(Date, primary_key=True)
    tokens: Mapped[int] = mapped_column(default=0)
    calls: Mapped[int] = mapped_column(default=0)


class AdminSession(Base):
    """A logged-in admin. Only a hash of the cookie's token is stored."""

    __tablename__ = "admin_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
