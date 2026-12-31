import json
from datetime import date, timedelta

import pytest
from sqlalchemy import select

from app.assistant.tools import Toolbox
from app.db.models import Appointment, Contact, Conversation
from app.services import appointments, schedule
from tests.test_appointments import NOW, db, first_opening  # noqa: F401  (fixture)


def toolbox(db, conversation_id=1, turn=10, phone=None, now=NOW, calendar="live"):
    return Toolbox(db, conversation_id, calendar, turn, phone, now)


def call(box, tool, /, **arguments):
    return json.loads(box.call(tool, json.dumps(arguments)))


def proposal(db, box, **changes):
    opening = first_opening(db)
    start = opening.start.astimezone(schedule.timezone())
    arguments = {"service": "cleaning", "date": start.date().isoformat(), "time": f"{start:%H:%M}",
                 "patient_name": "Ana Pérez", **changes}
    return call(box, "propose_appointment", **arguments), opening


def booked(db):
    with db.read() as session:
        return session.scalars(select(Appointment).where(Appointment.status == "booked")).all()


# --- Confirmation before booking ---------------------------------------------------------


def test_proposing_does_not_book(db):
    result, _ = proposal(db, toolbox(db))
    assert result["status"] == "waiting_for_confirmation" and "Ana Pérez" in result["summary"]
    assert booked(db) == []


def test_cannot_confirm_in_the_same_turn_as_the_proposal(db):
    box = toolbox(db, turn=10)
    proposal(db, box)
    assert "has not confirmed" in call(box, "confirm_pending_action")["error"]
    assert booked(db) == []


def test_confirming_in_a_later_message_books(db):
    _, opening = proposal(db, toolbox(db, turn=10))
    result = call(toolbox(db, turn=11), "confirm_pending_action")
    assert result["status"] == "booked"
    [appointment] = booked(db)
    assert (appointment.starts_at, appointment.conversation_id) == (opening.start, 1)
    assert "nothing waiting" in call(toolbox(db, turn=12), "confirm_pending_action")["error"]
    assert len(booked(db)) == 1


def test_nothing_to_confirm(db):
    assert "nothing waiting" in call(toolbox(db), "confirm_pending_action")["error"]


def test_proposal_expires(db):
    proposal(db, toolbox(db, turn=10))
    later = toolbox(db, turn=11, now=NOW + timedelta(minutes=31))
    assert "nothing waiting" in call(later, "confirm_pending_action")["error"]


def test_a_new_proposal_replaces_the_previous_one(db):
    box = toolbox(db, turn=10)
    with db.read() as session:
        first, second = appointments.openings(session, "live", "checkup", date(2027, 3, 2), NOW)[:2]
    for opening in (first, second):
        start = opening.start.astimezone(schedule.timezone())
        call(box, "propose_appointment", service="checkup", date=start.date().isoformat(), time=f"{start:%H:%M}",
             patient_name="Ana Pérez")
    call(toolbox(db, turn=11), "confirm_pending_action")
    assert [a.starts_at for a in booked(db)] == [second.start]


def test_another_patient_cannot_confirm_my_proposal(db):
    proposal(db, toolbox(db, conversation_id=1, turn=10))
    assert "nothing waiting" in call(toolbox(db, conversation_id=2, turn=11), "confirm_pending_action")["error"]


def test_slot_taken_between_proposal_and_confirmation(db):
    _, opening = proposal(db, toolbox(db, conversation_id=1, turn=10))
    proposal(db, toolbox(db, conversation_id=2, turn=20))
    call(toolbox(db, conversation_id=2, turn=21), "confirm_pending_action")
    assert "not available" in call(toolbox(db, conversation_id=1, turn=11), "confirm_pending_action")["error"]
    assert len(booked(db)) == 1


# --- The server checks what the model sends ------------------------------------------------------


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"service": "root_canal"}, "service"),
        ({"date": "28/12/2027"}, "date"),
        ({"date": "2027-02-30"}, "not a valid date"),
        ({"time": "10am"}, "time"),
        ({"time": "25:00"}, "not a valid time"),
        ({"patient_name": "x"}, "patient_name"),
        ({"patient_name": "Robert'); DROP TABLE--"}, "patient_name"),
        ({"dentist": "house"}, "dentist"),
        ({"conversation_id": 2}, "conversation_id"),  # the model cannot choose whose calendar it is
    ],
)
def test_invalid_arguments_are_rejected(db, changes, message):
    result, _ = proposal(db, toolbox(db), **changes)
    assert "error" in result and message in result["error"]
    assert booked(db) == []


def test_malformed_json_and_unknown_tools(db):
    box = toolbox(db)
    assert "Invalid arguments" in json.loads(box.call("check_availability", "{not json"))["error"]
    assert "Unknown tool" in json.loads(box.call("delete_everything", "{}"))["error"]


def test_availability_lists_free_times_and_skips_closed_days(db):
    result = call(toolbox(db), "check_availability", service="cleaning", date_from="2027-03-06", date_to="2027-03-09")
    dates = [d["date"] for d in result["days"]]
    assert "2027-03-06" not in dates and "2027-03-07" not in dates  # no adult dentist on Saturday, closed Sunday
    assert dates[0] == "2027-03-08"
    assert all(len(d["times"]) <= 8 for d in result["days"])
    assert result["price"] == "$110" and result["duration_minutes"] == 60


def test_availability_by_part_of_day(db):
    result = call(toolbox(db), "check_availability", service="checkup", date_from="2027-03-02", part_of_day="afternoon")
    assert all(t["time"] >= "12:00" for d in result["days"] for t in d["times"])


# --- Cancelling ------------------------------------------------------------------------------------


def book_for(db, conversation_id):
    proposal(db, toolbox(db, conversation_id=conversation_id, turn=10))
    return call(toolbox(db, conversation_id=conversation_id, turn=11), "confirm_pending_action")["appointment_id"]


def test_cancel_own_appointment_after_confirmation(db):
    appointment_id = book_for(db, 1)
    assert call(toolbox(db, turn=20), "propose_cancellation", appointment_id=appointment_id)["status"] == "waiting_for_confirmation"
    assert len(booked(db)) == 1
    assert call(toolbox(db, turn=21), "confirm_pending_action")["status"] == "cancelled"
    assert booked(db) == []
    assert "nothing waiting" in call(toolbox(db, turn=22), "confirm_pending_action")["error"]


def test_cannot_list_or_cancel_another_patients_appointment(db):
    appointment_id = book_for(db, 1)
    other = toolbox(db, conversation_id=2, turn=30)
    assert call(other, "list_my_appointments") == {"appointments": []}
    assert "no upcoming appointment" in call(other, "propose_cancellation", appointment_id=appointment_id)["error"]
    assert len(booked(db)) == 1


def test_late_cancellation_fee_is_reported(db):
    appointment_id = book_for(db, 1)
    with db.read() as session:
        starts_at = session.get(Appointment, appointment_id).starts_at
    near = starts_at - timedelta(hours=5)
    result = call(toolbox(db, turn=20, now=near), "propose_cancellation", appointment_id=appointment_id)
    assert "$40" in result["late_cancellation_fee"]
    early = call(toolbox(db, turn=20, now=starts_at - timedelta(hours=48)), "propose_cancellation",
                 appointment_id=appointment_id)
    assert "late_cancellation_fee" not in early


# --- Contact and handover ---------------------------------------------------------------------------


def test_save_contact_needs_a_phone_on_the_web(db):
    box = toolbox(db)
    assert "phone number" in call(box, "save_contact", name="Ana Pérez", reason="Insurance question")["error"]
    assert "phone" in call(box, "save_contact", name="Ana Pérez", phone="abc", reason="Insurance question")["error"]
    assert call(box, "save_contact", name="Ana Pérez", phone="+1 (512) 555-0199", reason="Insurance question")["status"] == "saved"
    with db.read() as session:
        contact = session.scalar(select(Contact))
    assert (contact.name, contact.phone, contact.reason) == ("Ana Pérez", "+15125550199", "Insurance question")


def test_save_contact_uses_the_whatsapp_number(db):
    call(toolbox(db, phone="5491122223333"), "save_contact", name="Ana Pérez", reason="Call me back")
    with db.read() as session:
        assert session.scalar(select(Contact)).phone == "5491122223333"


def test_request_human_marks_the_conversation(db):
    box = toolbox(db)
    assert call(box, "request_human", reason="Wants to talk to someone")["status"] == "handed_over"
    assert box.handed_off
    with db.read() as session:
        conversation = session.get(Conversation, 1)
    assert (conversation.status, conversation.handoff_reason) == ("human", "Wants to talk to someone")


def test_context_tells_the_model_about_pending_actions_and_closed_days(db):
    proposal(db, toolbox(db, turn=10))
    context = toolbox(db, turn=11).context()
    assert "Waiting for the patient's confirmation: book Standard cleaning" in context
    assert "Sun 2027-03-07 (closed on Sundays)" in context and "Mon 2027-03-01 (today)" in context


def test_tool_definitions_are_valid_for_the_model(db):
    definitions = {d["function"]["name"]: d["function"] for d in toolbox(db).definitions()}
    assert set(definitions) == {"check_availability", "propose_appointment", "list_my_appointments",
                                "propose_cancellation", "confirm_pending_action", "save_contact", "request_human"}
    parameters = definitions["propose_appointment"]["parameters"]
    assert parameters["additionalProperties"] is False
    assert "cleaning" in parameters["properties"]["service"]["enum"]
    assert set(parameters["required"]) == {"service", "date", "time", "patient_name"}


def test_context_lists_the_patients_own_booked_appointments(db):
    book_for(db, 1)
    context = toolbox(db, conversation_id=1, turn=20).context()
    assert "upcoming appointments (already booked): #1 Standard cleaning" in context
    assert "Nothing is waiting" in context
    assert "no upcoming appointments" in toolbox(db, conversation_id=2, turn=20).context()


def test_identical_proposal_keeps_the_original_turn(db):
    proposal(db, toolbox(db, turn=10))
    proposal(db, toolbox(db, turn=11))  # repeated word for word in the patient's next message
    assert call(toolbox(db, turn=11), "confirm_pending_action")["status"] == "booked"


def test_repeated_proposal_tells_the_model_it_can_confirm(db):
    first, _ = proposal(db, toolbox(db, turn=10))
    assert "ask them to confirm" in first["next_step"]
    again, _ = proposal(db, toolbox(db, turn=11))
    assert "call confirm_pending_action now" in again["next_step"]
    same_turn, _ = proposal(db, toolbox(db, turn=10))
    assert "ask them to confirm" in same_turn["next_step"]  # not yet shown to the patient
