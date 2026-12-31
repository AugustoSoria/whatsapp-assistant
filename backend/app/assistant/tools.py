"""
The actions the model can take. The model only chooses a tool and fills in its arguments: the server
checks every argument, decides on whose behalf it acts (the conversation, never a value from the model),
and books nothing until the patient confirms in a later message.
"""

import json
import logging
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select, update

from app.db.models import Contact, Conversation, PendingAction, utcnow
from app.db.session import Database
from app.services import appointments, schedule
from app.services.appointments import BookingError
from app.services.schedule import DENTISTS, SERVICES

logger = logging.getLogger(__name__)

PENDING_TTL = timedelta(minutes=30)
MAX_DAYS_PER_SEARCH = 14
MAX_TIMES_PER_DAY = 8
MAX_DAYS_WITH_TIMES = 4

ServiceKey = Literal[tuple(SERVICES)]  # type: ignore[valid-type]
DentistKey = Literal[tuple(DENTISTS)]  # type: ignore[valid-type]
IsoDate = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="YYYY-MM-DD")]
Name = Annotated[str, Field(min_length=2, max_length=80)]


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CheckAvailability(Args):
    """Free appointment times for a service. Call it before offering any time."""

    service: ServiceKey
    date_from: IsoDate = Field(description="First day to look at (YYYY-MM-DD).")
    date_to: IsoDate | None = Field(None, description=f"Last day, up to {MAX_DAYS_PER_SEARCH} days after date_from.")
    dentist: DentistKey | None = Field(None, description="Only if the patient asked for a specific dentist.")
    part_of_day: Literal["morning", "afternoon"] | None = None


class ProposeAppointment(Args):
    """Checks a booking and saves it as waiting for confirmation. It does NOT book."""

    service: ServiceKey
    date: IsoDate
    time: str = Field(pattern=r"^\d{2}:\d{2}$", description="Start time, 24-hour HH:MM, clinic local time.")
    patient_name: Name = Field(description="The patient's full name, as they wrote it.")
    dentist: DentistKey | None = None

    @field_validator("patient_name")
    @classmethod
    def looks_like_a_name(cls, value: str) -> str:
        if not re.fullmatch(r"[^\W\d_]+(?:[ '\-.][^\W\d_]+)*\.?", value):
            raise ValueError("must be a person's name")
        return value


class ConfirmPendingAction(Args):
    """Carries out the booking or cancellation waiting for confirmation. Only after the patient said yes."""


class ListMyAppointments(Args):
    """The patient's own upcoming appointments, with their numbers."""


class ProposeCancellation(Args):
    """Checks a cancellation and saves it as waiting for confirmation. It does NOT cancel."""

    appointment_id: int = Field(ge=1)


class SaveContact(Args):
    """Saves the patient's details so the clinic can call them back."""

    name: Name
    phone: str | None = Field(None, max_length=30, description="Only if the patient gave one.")
    reason: str = Field(min_length=2, max_length=200, description="Short reason, without health details.")

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value: str | None) -> str | None:
        if value is None:
            return None
        digits = re.sub(r"[\s().\-]", "", value)
        if not re.fullmatch(r"\+?\d{7,15}", digits):
            raise ValueError("must be a phone number with 7 to 15 digits")
        return digits


class RequestHuman(Args):
    """Hands the conversation to the clinic's team. The assistant stops replying in this chat."""

    reason: str = Field(min_length=2, max_length=200)


def _schema(model: type[Args]) -> dict:
    schema = model.model_json_schema()

    def clean(node):
        if isinstance(node, dict):
            node.pop("title", None)
            return {k: clean(v) for k, v in node.items()}
        if isinstance(node, list):
            return [clean(v) for v in node]
        return node

    parameters = clean({k: v for k, v in schema.items() if k != "description"})
    return {"type": "function", "function": {"name": None, "description": model.__doc__.strip(), "parameters": parameters}}


class Toolbox:
    """The tools for one conversation and one turn. Built by the worker for every reply."""

    def __init__(
        self, database: Database, conversation_id: int, calendar: str, turn_id: int, phone: str | None, now: datetime
    ) -> None:
        self._db = database
        self._conversation_id = conversation_id
        self._calendar = calendar
        self._turn_id = turn_id
        self._phone = phone
        self._now = now
        self.handed_off = False
        # Bookings and cancellations carried out in this turn. The patient gets their details from the server,
        # word for word, instead of in the model's own words.
        self.confirmed: list[dict] = []
        self._tools: dict[str, tuple[type[Args], Callable]] = {
            "check_availability": (CheckAvailability, self._check_availability),
            "propose_appointment": (ProposeAppointment, self._propose_appointment),
            "list_my_appointments": (ListMyAppointments, self._list_my_appointments),
            "propose_cancellation": (ProposeCancellation, self._propose_cancellation),
            "confirm_pending_action": (ConfirmPendingAction, self._confirm_pending_action),
            "save_contact": (SaveContact, self._save_contact),
            "request_human": (RequestHuman, self._request_human),
        }

    def definitions(self) -> list[dict]:
        result = []
        for name, (model, _) in self._tools.items():
            definition = _schema(model)
            definition["function"]["name"] = name
            result.append(definition)
        return result

    def call(self, name: str, arguments: str) -> str:
        """Always returns JSON for the model, also on errors, so it can correct itself."""
        if name not in self._tools:
            return json.dumps({"error": f"Unknown tool {name!r}."})
        model, handler = self._tools[name]
        try:
            args = model.model_validate_json(arguments or "{}")
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'arguments'}: {e['msg']}" for e in exc.errors())
            return json.dumps({"error": f"Invalid arguments. {problems}"})
        try:
            result = handler(args)
        except BookingError as exc:
            result = {"error": str(exc)}
        logger.info("Tool %s(%s) -> %s", name, arguments, str(result)[:200])
        return json.dumps(result, ensure_ascii=False)

    def context(self) -> str:
        """What the model must know about this patient's state, since tool results are not kept in the history."""
        local_today = self._now.astimezone(schedule.timezone()).date()
        days = []
        for offset in range(14):
            day = local_today + timedelta(days=offset)
            note = " (today)" if offset == 0 else ""
            if reason := schedule.closed_reason(day):
                note += f" ({reason})"
            days.append(f"{day:%a %Y-%m-%d}{note}")
        lines = ["Next 14 days: " + ", ".join(days) + "."]
        with self._db.read() as session:
            contact = session.scalar(select(Contact).where(Contact.conversation_id == self._conversation_id))
            pending = self._pending(session)
            if contact and contact.name:
                lines.append(f"Patient's name on file: {contact.name}.")
            lines.append(
                "The patient's phone number is known from the chat."
                if self._phone
                else "The patient's phone number is not known."
            )
            booked = appointments.upcoming(session, self._conversation_id, self._now)
            if booked:
                lines.append("The patient's upcoming appointments (already booked): " + "; ".join(
                    f"#{a.id} {SERVICES[a.service].name} with {DENTISTS[a.dentist].name} on "
                    f"{schedule.local_label(a.starts_at)} for {a.patient_name}"
                    for a in booked
                ) + ".")
            else:
                lines.append("The patient has no upcoming appointments.")
            if pending:
                lines.append(f"Waiting for the patient's confirmation: {self._describe(session, pending)}.")
            else:
                lines.append("Nothing is waiting for the patient's confirmation.")
        return "\n".join(lines)

    # --- Tools -------------------------------------------------------------------

    def _check_availability(self, args: CheckAvailability) -> dict:
        first = _parse_date(args.date_from)
        last = _parse_date(args.date_to) if args.date_to else first + timedelta(days=6)
        if last < first:
            raise BookingError("date_to is before date_from.")
        last = min(last, first + timedelta(days=MAX_DAYS_PER_SEARCH - 1))
        service = SERVICES[args.service]
        days = []
        with self._db.read() as session:
            day = first
            while day <= last and len(days) < MAX_DAYS_WITH_TIMES:
                try:
                    appointments.check_day(day, self._now)
                except BookingError:
                    day += timedelta(days=1)
                    continue
                found = appointments.openings(session, self._calendar, args.service, day, self._now, args.dentist)
                if args.part_of_day:
                    noon = appointments.to_utc(day, time(12))
                    found = [o for o in found if (o.start < noon) == (args.part_of_day == "morning")]
                if found:
                    step = max(1, len(found) // MAX_TIMES_PER_DAY)
                    days.append(
                        {
                            "date": day.isoformat(),
                            "day": schedule.day_label(day),
                            "times": [
                                {"time": f"{o.start.astimezone(schedule.timezone()):%H:%M}",
                                 "label": schedule.time_label(o.start), "dentist": DENTISTS[o.dentist].name}
                                for o in found[::step][:MAX_TIMES_PER_DAY]
                            ],
                        }
                    )
                day += timedelta(days=1)
        result = {"service": service.name, "duration_minutes": service.minutes, "price": service.price, "days": days}
        if not days:
            result["note"] = "No free times in those days. Try later dates."
        return result

    def _propose_appointment(self, args: ProposeAppointment) -> dict:
        day, at = _parse_date(args.date), _parse_time(args.time)
        with self._db.write() as session:
            if len(appointments.upcoming(session, self._conversation_id, self._now)) >= appointments.MAX_UPCOMING_PER_PATIENT:
                raise BookingError("This patient already has the most upcoming appointments allowed online.")
            opening = appointments.validate(session, self._calendar, args.service, day, at, self._now, args.dentist)
            data = {"service": args.service, "date": args.date, "time": args.time,
                    "dentist": opening.dentist, "patient_name": args.patient_name}
            action = self._save_pending(session, "book", data)
            return {
                "status": "waiting_for_confirmation",
                "summary": self._describe(session, action),
                "next_step": self._next_step(action, "Tell the patient these details and ask them to confirm. "
                                             "It is NOT booked yet."),
            }

    def _list_my_appointments(self, args: ListMyAppointments) -> dict:
        with self._db.read() as session:
            found = appointments.upcoming(session, self._conversation_id, self._now)
            return {
                "appointments": [
                    {"appointment_id": a.id, "service": SERVICES[a.service].name, "dentist": DENTISTS[a.dentist].name,
                     "when": schedule.local_label(a.starts_at), "patient_name": a.patient_name}
                    for a in found
                ]
            }

    def _propose_cancellation(self, args: ProposeCancellation) -> dict:
        with self._db.write() as session:
            appointment = appointments.find_own(session, self._conversation_id, args.appointment_id, self._now)
            action = self._save_pending(session, "cancel", {"appointment_id": appointment.id})
            result = {
                "status": "waiting_for_confirmation",
                "summary": self._describe(session, action),
                "next_step": self._next_step(action, "Ask the patient to confirm the cancellation. It is NOT cancelled yet."),
            }
            if appointments.late_cancellation(appointment, self._now):
                result["late_cancellation_fee"] = "Less than 24 hours' notice: a $40 fee applies (not for emergencies)."
            return result

    def _confirm_pending_action(self, args: ConfirmPendingAction) -> dict:
        with self._db.write() as session:
            action = self._pending(session)
            if action is None:
                raise BookingError("There is nothing waiting for confirmation. Propose it first.")
            if action.proposed_in_turn >= self._turn_id:
                # Proposed in this same turn: the patient has not seen the details yet.
                raise BookingError("The patient has not confirmed yet. Show them the details and wait for their answer.")
            data = json.loads(action.data)
            action.status = "done"
            if action.kind == "book":
                appointment = appointments.book(
                    session, self._calendar, self._conversation_id, data["service"], _parse_date(data["date"]),
                    _parse_time(data["time"]), data["patient_name"], self._now, data["dentist"],
                )
                self._remember_name(session, data["patient_name"])
                self.confirmed.append({"status": "booked", "appointment": appointment, "late_fee": False})
                return {"status": "booked", "appointment_id": appointment.id, "details": self._describe(session, action),
                        "next_step": _CONFIRMATION_SENT}
            appointment = appointments.cancel(session, self._conversation_id, data["appointment_id"], self._now)
            late = appointments.late_cancellation(appointment, self._now)
            self.confirmed.append({"status": "cancelled", "appointment": appointment, "late_fee": late})
            result = {"status": "cancelled", "details": self._describe(session, action), "next_step": _CONFIRMATION_SENT}
            if late:
                result["late_cancellation_fee"] = "$40"
            return result

    def _save_contact(self, args: SaveContact) -> dict:
        phone = args.phone or self._phone
        if phone is None:
            raise BookingError("Ask the patient for a phone number first.")
        with self._db.write() as session:
            contact = self._contact(session)
            contact.name, contact.phone, contact.reason, contact.updated_at = args.name, phone, args.reason, utcnow()
        return {"status": "saved", "next_step": "Tell the patient the team will call them during opening hours."}

    def _request_human(self, args: RequestHuman) -> dict:
        with self._db.write() as session:
            session.execute(
                update(Conversation)
                .where(Conversation.id == self._conversation_id)
                .values(status="human", handoff_reason=args.reason, handoff_at=utcnow())
            )
        self.handed_off = True
        return {
            "status": "handed_over",
            "next_step": "Tell the patient a team member will reply in this chat during opening hours, say what "
            "those hours are, and give the phone number in case it is urgent. You will not reply again in this chat.",
        }

    # --- Helpers -----------------------------------------------------------------

    def _pending(self, session) -> PendingAction | None:
        return session.scalar(
            select(PendingAction).where(
                PendingAction.conversation_id == self._conversation_id,
                PendingAction.status == "pending",
                PendingAction.expires_at > self._now,
            )
        )

    def _save_pending(self, session, kind: str, data: dict) -> PendingAction:
        current = self._pending(session)
        if current is not None and current.kind == kind and json.loads(current.data) == data:
            # The same proposal again (models do repeat themselves): keep the original, and the turn it was
            # shown in. Replacing it would reset that turn and block the confirmation forever.
            return current
        session.execute(
            update(PendingAction)
            .where(PendingAction.conversation_id == self._conversation_id, PendingAction.status == "pending")
            .values(status="replaced")
        )
        action = PendingAction(
            conversation_id=self._conversation_id, kind=kind, data=json.dumps(data),
            proposed_in_turn=self._turn_id, expires_at=self._now + PENDING_TTL,
        )
        session.add(action)
        session.flush()
        return action

    def _next_step(self, action: PendingAction, first_time: str) -> str:
        if action.proposed_in_turn < self._turn_id:
            # Repeated: the patient already saw these details in an earlier message.
            return ("The patient already saw exactly these details in an earlier message. If their latest message "
                    "confirms them, call confirm_pending_action now instead of asking again.")
        return first_time

    def _describe(self, session, action: PendingAction) -> str:
        data = json.loads(action.data)
        if action.kind == "book":
            start = appointments.to_utc(_parse_date(data["date"]), _parse_time(data["time"]))
            service = SERVICES[data["service"]]
            return (
                f"book {service.name} ({service.minutes} minutes, {service.price}) with "
                f"{DENTISTS[data['dentist']].name} on {schedule.local_label(start)} for {data['patient_name']}"
            )
        appointment = session.get(appointments.Appointment, data["appointment_id"])
        return (
            f"cancel appointment {appointment.id}: {SERVICES[appointment.service].name} with "
            f"{DENTISTS[appointment.dentist].name} on {schedule.local_label(appointment.starts_at)}"
        )

    def _contact(self, session) -> Contact:
        contact = session.scalar(select(Contact).where(Contact.conversation_id == self._conversation_id))
        if contact is None:
            contact = Contact(conversation_id=self._conversation_id, phone=self._phone)
            session.add(contact)
        return contact

    def _remember_name(self, session, name: str) -> None:
        contact = self._contact(session)
        contact.name, contact.updated_at = name, utcnow()


_CONFIRMATION_SENT = (
    "The patient automatically receives a message with the exact details. Do not repeat the date, time, dentist "
    "or fee: just answer anything else they asked, or close in one short sentence."
)


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise BookingError(f"{value!r} is not a valid date (YYYY-MM-DD).") from None


def _parse_time(value: str) -> time:
    try:
        return time.fromisoformat(value)
    except ValueError:
        raise BookingError(f"{value!r} is not a valid time (HH:MM, 24-hour).") from None
