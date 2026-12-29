"""
Answers messages in the background, using the messages table as the queue.

The webhook only saves the message and returns 200. Work that was pending when the server stopped is picked
up at the next start, because it lives in the database and not in memory.

It assumes a single server process: `_busy` is what keeps a conversation from being handled twice at once.
"""

import asyncio
import logging
from contextlib import suppress
from datetime import timedelta

from sqlalchemy import select

from app.assistant.engine import Assistant, Incoming, Turn
from app.assistant.tools import Toolbox
from app.channels.base import Channel, PermanentSendError, Recipient, TemporarySendError
from app.config import get_settings
from app.db.models import Conversation, Message, utcnow
from app.db.session import Database

logger = logging.getLogger(__name__)

_RETRY_DELAYS = (5, 30, 120)
_IDLE_POLL_SECONDS = 1.0


class Worker:
    def __init__(self, database: Database, assistant: Assistant, channels: dict[str, Channel]) -> None:
        self._db = database
        self._assistant = assistant
        self._channels = channels
        self._wake = asyncio.Event()
        self._busy: set[int] = set()
        self._tasks: set[asyncio.Task] = set()

    def wake(self) -> None:
        """Call from the event loop after saving a message, so it does not wait for the next poll."""
        self._wake.set()

    async def run(self) -> None:
        limit = get_settings().worker_concurrency
        while True:
            self._wake.clear()
            try:
                for conversation_id in await asyncio.to_thread(self.due_conversations):
                    if conversation_id not in self._busy and len(self._busy) < limit:
                        self._busy.add(conversation_id)
                        task = asyncio.create_task(self._run_one(conversation_id))
                        self._tasks.add(task)
                        task.add_done_callback(self._tasks.discard)
            except Exception:
                logger.exception("The worker could not read the queue")
            with suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), _IDLE_POLL_SECONDS)

    async def stop(self) -> None:
        """Lets the replies in progress finish."""
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=20)

    async def _run_one(self, conversation_id: int) -> None:
        try:
            await asyncio.to_thread(self.process, conversation_id)
        except Exception:
            logger.exception("Could not process conversation %s", conversation_id)
            await asyncio.sleep(_IDLE_POLL_SECONDS)  # still busy meanwhile: no tight loop if the database fails
        finally:
            self._busy.discard(conversation_id)
            self._wake.set()

    # --- Synchronous part, runs in a thread --------------------------------------

    def due_conversations(self) -> list[int]:
        with self._db.read() as session:
            query = select(Message.conversation_id).where(
                Message.status == "pending",
                Message.next_attempt_at <= utcnow(),
                Message.channel.in_(self._channels),
            )
            return list(dict.fromkeys(session.scalars(query.order_by(Message.id))))

    def process(self, conversation_id: int) -> None:
        self._deliver(conversation_id)  # replies left over from a failed attempt or a restart go first
        try:
            self._answer(conversation_id)
        except Exception as exc:
            logger.exception("Could not answer conversation %s", conversation_id)
            self._postpone_inbound(conversation_id, exc)
            return
        self._deliver(conversation_id)

    def _answer(self, conversation_id: int) -> None:
        settings = get_settings()
        now = utcnow()
        with self._db.write() as session:
            conversation = session.get(Conversation, conversation_id)
            query = self._pending(conversation_id, "user").where(Message.next_attempt_at <= now)
            pending = session.scalars(query.order_by(Message.sent_at, Message.id)).all()
            for message in pending:
                if message.sent_at < now - timedelta(hours=settings.max_message_age_hours):
                    message.status = "expired"
            pending = [m for m in pending if m.status == "pending"]
            if conversation is None or not pending:
                return
            if conversation.status == "human":
                # Handed over: the messages stay for the team, and the assistant does not answer.
                for message in pending:
                    message.status = "done"
                return
            history = session.scalars(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.kind == "text",
                    Message.status.not_in(["pending", "failed", "expired"]),
                )
                .order_by(Message.id.desc())
                .limit(settings.history_max_messages)
            ).all()
            channel = conversation.channel
            language = conversation.language
            phone = conversation.phone

        if pending[-1].external_id:
            self._channels[channel].show_typing(pending[-1].external_id)

        # Several messages in a row ("hi" / "how much is a cleaning?") get a single answer.
        # WhatsApp numbers share the real calendar; each web visitor has a private one (see Appointment.calendar).
        calendar = f"web:{conversation_id}" if channel == "web" else "live"
        toolbox = Toolbox(self._db, conversation_id, calendar, pending[-1].id, phone, utcnow())
        result = self._assistant.respond(
            # What the clinic's team wrote is part of the conversation the assistant takes over again.
            history=[
                Turn("assistant", f"(Message from the clinic's team) {m.text}") if m.role == "staff" else Turn(m.role, m.text)
                for m in reversed(history)
            ],
            incoming=[Incoming(m.text, readable=m.kind == "text") for m in pending],
            language=language,
            toolbox=toolbox,
        )

        # The answer and the "done" mark are saved together, so a crash cannot leave one without the other.
        with self._db.write() as session:
            for message in pending:
                session.get(Message, message.id).status = "done"
            session.get(Conversation, conversation_id).language = result.language
            for reply in result.replies:
                session.add(
                    Message(
                        conversation_id=conversation_id,
                        channel=channel,
                        role="assistant",
                        kind=reply.kind,
                        text=reply.text,
                    )
                )
                session.flush()  # keeps the IDs in the order of the replies

    def _deliver(self, conversation_id: int) -> None:
        with self._db.read() as session:
            conversation = session.get(Conversation, conversation_id)
            outgoing = session.scalars(self._pending(conversation_id, "assistant", "staff").order_by(Message.id)).all()
        for message in outgoing:
            if message.next_attempt_at > utcnow():
                return  # keeps the order: later replies wait for this one
            status, error, external_id = "sent", None, None
            try:
                external_id = self._channels[message.channel].send_text(
                    Recipient(conversation.user_key, conversation.phone), message.text
                )
            except PermanentSendError as exc:
                status, error = "failed", str(exc)
            except TemporarySendError as exc:
                error = str(exc)
                status = "pending" if message.attempts + 1 < get_settings().max_attempts else "failed"
            if error is not None:
                logger.error("Message %s not sent (%s): %s", message.id, status, error)
            with self._db.write() as session:
                row = session.get(Message, message.id)
                row.status, row.external_id, row.error = status, external_id, error and error[:300]
                row.attempts += 1
                if status == "pending":
                    row.next_attempt_at = utcnow() + self._delay(row.attempts)
            if status == "pending":
                return

    def _postpone_inbound(self, conversation_id: int, exc: Exception) -> None:
        now = utcnow()
        with self._db.write() as session:
            query = self._pending(conversation_id, "user").where(Message.next_attempt_at <= now)
            for message in session.scalars(query).all():
                message.attempts += 1
                message.error = f"{type(exc).__name__}: {exc}"[:300]
                message.next_attempt_at = now + self._delay(message.attempts)
                if message.attempts >= get_settings().max_attempts:
                    message.status = "failed"

    @staticmethod
    def _delay(attempts: int) -> timedelta:
        return timedelta(seconds=_RETRY_DELAYS[min(attempts, len(_RETRY_DELAYS)) - 1])

    @staticmethod
    def _pending(conversation_id: int, *roles: str):
        return select(Message).where(
            Message.conversation_id == conversation_id, Message.role.in_(roles), Message.status == "pending"
        )
