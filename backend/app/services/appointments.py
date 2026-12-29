"""
Booking and cancelling. Every input is checked here, whatever the model sent: these functions are the only
way to touch the calendar, and they always act on behalf of one conversation.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Appointment, AppointmentSlot
from app.services import schedule
from app.services.schedule import DENTISTS, SERVICES, SLOT

MAX_UPCOMING_PER_PATIENT = 3


class BookingError(Exception):
    """A reason the model can pass on to the patient."""


@dataclass(frozen=True)
class Opening:
    start: datetime  # UTC
    dentist: str


def _blocks(start: datetime, minutes: int) -> list[datetime]:
    return [start + i * SLOT for i in range(minutes // 30)]


def _taken(session: Session, calendar: str, start: datetime, end: datetime) -> set[tuple[str, datetime]]:
    rows = session.execute(
        select(AppointmentSlot.dentist, AppointmentSlot.slot_start).where(
            AppointmentSlot.calendar == calendar,
            AppointmentSlot.slot_start >= start,
            AppointmentSlot.slot_start < end,
        )
    )
    return {(dentist, slot) for dentist, slot in rows}


def to_utc(day: date, at: time) -> datetime:
    local = datetime.combine(day, at, tzinfo=schedule.timezone())
    utc = local.astimezone(timezone.utc)
    if utc.astimezone(schedule.timezone()).replace(tzinfo=None) != local.replace(tzinfo=None):
        raise BookingError("That local time does not exist (daylight saving change).")
    return utc


def check_day(day: date, now: datetime) -> None:
    today = now.astimezone(schedule.timezone()).date()
    if day < today:
        raise BookingError("That date is in the past.")
    if day > today + timedelta(days=schedule.MAX_DAYS_AHEAD):
        raise BookingError(f"Appointments can be booked up to {schedule.MAX_DAYS_AHEAD} days ahead.")
    if reason := schedule.closed_reason(day):
        raise BookingError(f"The clinic is {reason}.")


def openings(
    session: Session, calendar: str, service_key: str, day: date, now: datetime, dentist: str | None = None
) -> list[Opening]:
    """Free start times for the service on that day, each with the first dentist free for it."""
    service = SERVICES[service_key]
    hours = schedule.opening_hours(day)
    if hours is None:
        return []
    dentists = [d for d in service.dentists if dentist in (None, d) and day.weekday() in DENTISTS[d].weekdays]
    opens, closes = to_utc(day, hours[0]), to_utc(day, hours[1])
    taken = _taken(session, calendar, opens, closes)
    duration = timedelta(minutes=service.minutes)

    found = []
    start = opens
    # Every appointment ends by closing time, so the last one starts 30 minutes before at the latest.
    while start + duration <= closes:
        if start >= now + schedule.MIN_NOTICE:
            for d in dentists:
                blocks = _blocks(start, service.minutes)
                if all((d, b) not in taken and not schedule.taken_by_demo_patients(d, b) for b in blocks):
                    found.append(Opening(start, d))
                    break
        start += SLOT
    return found


def validate(
    session: Session, calendar: str, service_key: str, day: date, at: time, now: datetime, dentist: str | None
) -> Opening:
    """The opening for exactly that request, or a BookingError saying why not."""
    if service_key not in SERVICES:
        raise BookingError(f"Unknown service. Bookable services: {', '.join(SERVICES)}.")
    service = SERVICES[service_key]
    if dentist is not None and dentist not in service.dentists:
        names = ", ".join(DENTISTS[d].name for d in service.dentists)
        raise BookingError(f"{service.name} is done by {names}.")
    if dentist is not None and day.weekday() not in DENTISTS[dentist].weekdays:
        raise BookingError(f"{DENTISTS[dentist].name} does not see patients on {day:%A}s.")
    check_day(day, now)
    if at.minute not in (0, 30) or at.second or at.microsecond:
        raise BookingError("Appointments start on the hour or at half past.")
    hours = schedule.opening_hours(day)
    start = to_utc(day, at)
    if at < hours[0] or start + timedelta(minutes=service.minutes) > to_utc(day, hours[1]):
        raise BookingError(
            f"That time is outside opening hours for a {service.minutes}-minute appointment on {day:%A}s "
            f"({hours[0]:%H:%M} to {hours[1]:%H:%M})."
        )
    if start < now + schedule.MIN_NOTICE:
        raise BookingError("Online bookings need at least 2 hours' notice. For sooner, call the clinic.")
    match = next((o for o in openings(session, calendar, service_key, day, now, dentist) if o.start == start), None)
    if match is None:
        raise BookingError("That time is not available. Check availability again and offer other times.")
    return match


def upcoming(session: Session, conversation_id: int, now: datetime) -> list[Appointment]:
    return list(
        session.scalars(
            select(Appointment)
            .where(
                Appointment.conversation_id == conversation_id,
                Appointment.status == "booked",
                Appointment.starts_at > now,
            )
            .order_by(Appointment.starts_at)
        )
    )


def book(
    session: Session,
    calendar: str,
    conversation_id: int,
    service_key: str,
    day: date,
    at: time,
    patient_name: str,
    now: datetime,
    dentist: str | None = None,
) -> Appointment:
    if len(upcoming(session, conversation_id, now)) >= MAX_UPCOMING_PER_PATIENT:
        raise BookingError(
            f"This patient already has {MAX_UPCOMING_PER_PATIENT} upcoming appointments, the most allowed online."
        )
    opening = validate(session, calendar, service_key, day, at, now, dentist)
    service = SERVICES[service_key]
    appointment = Appointment(
        calendar=calendar,
        conversation_id=conversation_id,
        dentist=opening.dentist,
        service=service_key,
        starts_at=opening.start,
        ends_at=opening.start + timedelta(minutes=service.minutes),
        patient_name=patient_name,
    )
    session.add(appointment)
    try:
        # A savepoint, so a lost race does not undo the rest of the transaction.
        with session.begin_nested():
            session.flush()
            session.add_all(
                AppointmentSlot(appointment_id=appointment.id, calendar=calendar, dentist=opening.dentist, slot_start=b)
                for b in _blocks(opening.start, service.minutes)
            )
            session.flush()
    except IntegrityError:
        raise BookingError("Someone else just booked that time. Check availability again.") from None
    return appointment


def find_own(session: Session, conversation_id: int, appointment_id: int, now: datetime) -> Appointment:
    """Another patient's appointment looks exactly like one that does not exist."""
    appointment = session.get(Appointment, appointment_id)
    if (
        appointment is None
        or appointment.conversation_id != conversation_id
        or appointment.status != "booked"
        or appointment.starts_at <= now
    ):
        raise BookingError("This patient has no upcoming appointment with that number.")
    return appointment


def cancel(session: Session, conversation_id: int, appointment_id: int, now: datetime) -> Appointment:
    appointment = find_own(session, conversation_id, appointment_id, now)
    appointment.status, appointment.cancelled_at = "cancelled", now
    for slot in session.scalars(select(AppointmentSlot).where(AppointmentSlot.appointment_id == appointment.id)):
        session.delete(slot)
    session.flush()
    return appointment


def late_cancellation(appointment: Appointment, now: datetime) -> bool:
    return appointment.starts_at - now < timedelta(hours=24)
