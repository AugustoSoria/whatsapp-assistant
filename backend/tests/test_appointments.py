from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db.models import Appointment, AppointmentSlot, Conversation
from app.db.session import Database
from app.services import appointments, schedule
from app.services.appointments import BookingError

# Monday, March 1, 2027, 9:00 AM in Austin (UTC-6).
NOW = datetime(2027, 3, 1, 15, 0, tzinfo=timezone.utc)
CALENDAR = "live"


@pytest.fixture
def db(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    database.create_tables()
    with database.write() as session:
        session.add_all([Conversation(channel="whatsapp", user_key=f"user{i}") for i in (1, 2)])
    yield database
    database.engine.dispose()


def local(moment):
    return moment.astimezone(schedule.timezone())


def first_opening(db, service="cleaning", day=date(2027, 3, 2), calendar=CALENDAR, dentist=None):
    with db.read() as session:
        found = appointments.openings(session, calendar, service, day, NOW, dentist)
    assert found, "the test needs a free time that day"
    return found[0]


def book(db, opening, conversation_id=1, service="cleaning", calendar=CALENDAR, dentist=None, now=NOW):
    start = local(opening.start)
    with db.write() as session:
        appointment = appointments.book(
            session, calendar, conversation_id, service, start.date(), start.time(), "Ana Pérez", now,
            dentist or opening.dentist,
        )
        return appointment.id


# --- Double booking -------------------------------------------------------------------


def test_same_time_cannot_be_booked_twice(db):
    opening = first_opening(db)
    book(db, opening, conversation_id=1)
    with pytest.raises(BookingError, match="not available"):
        book(db, opening, conversation_id=2)


def test_the_database_itself_rejects_a_double_booking(db):
    """Even code that skipped every check could not write it."""
    opening = first_opening(db)
    appointment_id = book(db, opening)
    with pytest.raises(IntegrityError), db.write() as session:
        session.add(
            AppointmentSlot(appointment_id=appointment_id, calendar=CALENDAR, dentist=opening.dentist,
                            slot_start=opening.start)
        )


def test_overlapping_appointments_of_different_lengths_are_rejected(db):
    with db.read() as session:
        cleanings = appointments.openings(session, CALENDAR, "cleaning", date(2027, 3, 2), NOW, "marsh")
        checkups = {o.start for o in appointments.openings(session, CALENDAR, "checkup", date(2027, 3, 2), NOW, "marsh")}
    # A 60-minute cleaning whose second half is free for a 30-minute check-up.
    opening = next(o for o in cleanings if o.start + schedule.SLOT in checkups)
    book(db, opening, dentist="marsh")
    second_half = local(opening.start + schedule.SLOT)
    with pytest.raises(BookingError, match="not available"), db.write() as session:
        appointments.book(session, CALENDAR, 2, "checkup", second_half.date(), second_half.time(), "Bo Li", NOW, "marsh")


def test_simultaneous_requests_book_only_once(db):
    opening = first_opening(db)

    def attempt(conversation_id):
        try:
            book(db, opening, conversation_id=conversation_id % 2 + 1)
            return "booked"
        except BookingError:
            return "rejected"

    with ThreadPoolExecutor(8) as pool:
        outcomes = list(pool.map(attempt, range(16)))
    assert outcomes.count("booked") == 1
    with db.read() as session:
        assert session.query(Appointment).count() == 1


def test_web_visitors_have_separate_calendars(db):
    opening = first_opening(db, calendar="web:1")
    book(db, opening, conversation_id=1, calendar="web:1")
    book(db, opening, conversation_id=2, calendar="web:2")


def test_cancelling_frees_the_time(db):
    opening = first_opening(db)
    appointment_id = book(db, opening, conversation_id=1)
    with db.write() as session:
        appointments.cancel(session, 1, appointment_id, NOW)
    book(db, opening, conversation_id=2)


# --- Each patient only sees and cancels their own ------------------------------------------


def test_patient_cannot_cancel_or_see_another_patients_appointment(db):
    appointment_id = book(db, first_opening(db), conversation_id=1)
    with db.write() as session:
        with pytest.raises(BookingError) as other:
            appointments.cancel(session, 2, appointment_id, NOW)
        with pytest.raises(BookingError) as missing:
            appointments.cancel(session, 2, 9999, NOW)
        assert str(other.value) == str(missing.value)  # nothing reveals that it exists
        assert appointments.upcoming(session, 2, NOW) == []
        assert [a.id for a in appointments.upcoming(session, 1, NOW)] == [appointment_id]


def test_past_or_cancelled_appointments_cannot_be_cancelled(db):
    appointment_id = book(db, first_opening(db))
    with db.write() as session, pytest.raises(BookingError):
        appointments.cancel(session, 1, appointment_id, NOW + timedelta(days=30))
    with db.write() as session:
        appointments.cancel(session, 1, appointment_id, NOW)
    with db.write() as session, pytest.raises(BookingError):
        appointments.cancel(session, 1, appointment_id, NOW)


def test_limit_of_upcoming_appointments_per_patient(db):
    with db.read() as session:
        found = appointments.openings(session, CALENDAR, "checkup", date(2027, 3, 3), NOW)
    for opening in found[:3]:
        book(db, opening, service="checkup")
    with pytest.raises(BookingError, match="already has 3"):
        book(db, found[3], service="checkup")


# --- Dates, hours and time zone ---------------------------------------------------------------


@pytest.mark.parametrize(
    "day, at, service, dentist, message",
    [
        (date(2027, 3, 7), time(10), "cleaning", None, "closed on Sundays"),
        (date(2027, 2, 26), time(10), "cleaning", None, "in the past"),
        (date(2027, 5, 3), time(10), "cleaning", None, "60 days ahead"),
        (date(2027, 3, 2), time(10, 15), "cleaning", None, "on the hour or at half past"),
        (date(2027, 3, 2), time(7, 30), "cleaning", None, "outside opening hours"),
        (date(2027, 3, 5), time(14), "whitening", None, "outside opening hours"),  # ends 15:30, Friday closes 15:00
        (date(2027, 3, 2), time(18), "checkup", None, "outside opening hours"),
        (date(2027, 3, 6), time(10), "cleaning", "marsh", "does not see patients on Saturdays"),
        (date(2027, 3, 2), time(10), "whitening", "marsh", "is done by Dr. Owen Tran"),
        (date(2027, 3, 1), time(10), "checkup", None, "2 hours' notice"),
        (date(2027, 3, 2), time(10), "root_canal", None, "Unknown service"),
    ],
)
def test_invalid_requests_are_rejected_with_a_reason(db, day, at, service, dentist, message):
    with db.read() as session, pytest.raises(BookingError, match=message):
        appointments.validate(session, CALENDAR, service, day, at, NOW, dentist)


def test_holidays_are_closed(db):
    november = datetime(2027, 11, 1, 15, 0, tzinfo=timezone.utc)
    with db.read() as session:
        with pytest.raises(BookingError, match="closed on Thanksgiving Day"):
            appointments.validate(session, CALENDAR, "cleaning", date(2027, 11, 25), time(10), november, None)
        assert appointments.openings(session, CALENDAR, "cleaning", date(2027, 11, 26), november) == []


def test_last_appointment_starts_30_minutes_before_closing(db):
    with db.read() as session:
        starts = [local(o.start).time() for o in appointments.openings(session, CALENDAR, "checkup", date(2027, 3, 3), NOW, "marsh")]
        whitening = [local(o.start).time() for o in appointments.openings(session, CALENDAR, "whitening", date(2027, 3, 5), NOW)]
    assert max(starts) <= time(17, 30)
    assert max(whitening) <= time(13, 30)  # 90 minutes, Friday closes at 15:00


def test_saturday_only_offers_children(db):
    with db.read() as session:
        assert appointments.openings(session, CALENDAR, "cleaning", date(2027, 3, 6), NOW) == []
        assert all(o.dentist == "nair" for o in appointments.openings(session, CALENDAR, "child_checkup", date(2027, 3, 6), NOW))


@pytest.mark.parametrize("day, utc_hour", [(date(2027, 3, 12), 16), (date(2027, 3, 15), 15)])
def test_local_time_is_stored_in_utc_across_daylight_saving(day, utc_hour):
    """Clocks move forward on March 14, 2027: 10 AM in Austin is 16:00 UTC before and 15:00 UTC after."""
    assert appointments.to_utc(day, time(10)) == datetime.combine(day, time(utc_hour), tzinfo=timezone.utc)


def test_booked_time_reads_back_as_the_same_local_time(db):
    opening = first_opening(db, day=date(2027, 3, 16))
    appointment_id = book(db, opening)
    with db.read() as session:
        stored = session.get(Appointment, appointment_id)
    assert stored.starts_at.tzinfo is not None
    assert local(stored.starts_at) == local(opening.start)
    assert stored.ends_at - stored.starts_at == timedelta(minutes=60)


def test_holidays_are_computed_for_each_year():
    assert {d.isoformat() for d in schedule.holidays(2026)} >= {"2026-05-25", "2026-09-07", "2026-11-26", "2026-11-27"}
    assert schedule.closed_reason(date(2027, 7, 4)) == "closed on Independence Day"


def test_openings_respect_notice_and_hours(db):
    with db.read() as session:
        today = appointments.openings(session, CALENDAR, "checkup", date(2027, 3, 1), NOW)
    assert today and all(o.start >= NOW + timedelta(hours=2) for o in today)
    assert all(time(8) <= local(o.start).time() <= time(17, 30) for o in today)


def test_slots_are_stored_per_half_hour(db):
    appointment_id = book(db, first_opening(db, service="whitening", dentist="tran"), service="whitening")
    with db.read() as session:
        slots = session.scalars(select(AppointmentSlot).where(AppointmentSlot.appointment_id == appointment_id)).all()
    assert len(slots) == 3


def test_labels_in_both_languages():
    morning = datetime(2027, 3, 16, 14, 30, tzinfo=timezone.utc)  # 9:30 AM in Austin (UTC-5 after March 14)
    assert schedule.local_label(morning) == "Tuesday, March 16, 2027 at 9:30 AM"
    assert schedule.local_label(morning, "es") == "martes 16 de marzo de 2027 a las 9:30 a. m."
    assert schedule.local_label(morning + timedelta(hours=4), "es").endswith("a las 1:30 p. m.")
