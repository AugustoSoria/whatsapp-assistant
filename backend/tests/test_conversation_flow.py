"""The whole path: a message in, the model calling tools, the worker saving and sending the reply."""

import json

from sqlalchemy import select

from app.assistant.engine import MAX_TOOL_ROUNDS
from app.assistant.llm import LLMReply, ToolCall
from app.db.models import Appointment, Conversation, Message
from app.db.models import utcnow
from app.services import appointments, conversations, schedule
from tests.conftest import wa_message, wa_payload


def tool(name, **arguments):
    return LLMReply("", [ToolCall(f"call_{name}", name, json.dumps(arguments))])


def next_free_cleaning(env):
    from datetime import timedelta

    tz = schedule.timezone()
    with env.database.read() as session:
        day = utcnow().astimezone(tz).date() + timedelta(days=1)
        while not (found := appointments.openings(session, "live", "cleaning", day, utcnow())):
            day += timedelta(days=1)
    start = found[0].start.astimezone(tz)
    return {"service": "cleaning", "date": start.date().isoformat(), "time": f"{start:%H:%M}", "patient_name": "Ana Pérez"}


def booked(env):
    with env.database.read() as session:
        return session.scalars(select(Appointment).where(Appointment.status == "booked")).all()


def say(env, text, message_id):
    env.post_webhook(wa_payload(wa_message(id=message_id, text=text)))
    env.work()


def test_booking_takes_a_confirmation_in_a_later_message(env):
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), LLMReply("Shall I book it?")]
    say(env, "Book me a cleaning, I'm Ana Pérez", "wamid.1")
    assert booked(env) == []
    tool_result = json.loads(env.llm.calls[1][-1]["content"])
    assert tool_result["status"] == "waiting_for_confirmation"

    env.llm.script = [tool("confirm_pending_action"), LLMReply("Done, see you then!")]
    say(env, "Yes, please", "wamid.2")
    [appointment] = booked(env)
    assert appointment.calendar == "live" and appointment.patient_name == "Ana Pérez"
    sent = [text for _, text in env.whatsapp.sent]
    assert sent[0] == "Shall I book it?" and sent[2] == "Done, see you then!"
    when = schedule.local_label(appointment.starts_at)
    assert sent[1] == (f"✅ Booked: Standard cleaning with {schedule.DENTISTS[appointment.dentist].name} on {when}, "
                       "for Ana Pérez. To change or cancel it, write here or call (512) 555-0142.")


def test_model_cannot_book_without_waiting_for_the_patient(env):
    """Even if the model proposes and confirms in one go, nothing is booked."""
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), tool("confirm_pending_action"), LLMReply("Booked!")]
    say(env, "Book me a cleaning", "wamid.1")
    assert booked(env) == []
    assert "has not confirmed" in env.llm.calls[2][-1]["content"]


def test_model_cannot_act_on_another_conversation(env):
    say(env, "hi", "wamid.1")  # conversation 1
    env.post_webhook(wa_payload(wa_message(id="wamid.2", phone="5491100000002", text="hi")))
    env.work()  # conversation 2
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot, conversation_id=2), LLMReply("ok")]
    say(env, "Book it for the other patient", "wamid.3")
    assert "conversation_id" in env.llm.calls[-1][-1]["content"]
    assert booked(env) == []


def test_handover_pauses_the_assistant_until_reactivated(env):
    env.llm.script = [tool("request_human", reason="Asked for a person"), LLMReply("A team member will reply here.")]
    say(env, "I want to talk to a person", "wamid.1")
    calls_before = len(env.llm.calls)

    say(env, "Hello? Anyone?", "wamid.2")
    assert len(env.llm.calls) == calls_before  # the model is not called
    assert [text for _, text in env.whatsapp.sent] == ["A team member will reply here."]
    assert env.messages()[-1].text == "Hello? Anyone?" and env.messages()[-1].status == "done"  # kept for the team

    with env.database.write() as session:
        conversation_id = session.scalar(select(Conversation.id))
        assert conversations.reactivate(session, conversation_id)
        assert not conversations.reactivate(session, conversation_id)  # already active
    say(env, "Thanks, how much is a cleaning?", "wamid.3")
    assert env.whatsapp.sent[-1][1] == "A standard cleaning costs $110."


def test_web_shows_the_handover(env):
    env.llm.script = [tool("request_human", reason="Asked for a person"), LLMReply("A team member will reply here.")]
    env.client.post("/api/chat/messages", json={"text": "I want a person"})
    env.work()
    env.client.post("/api/chat/messages", json={"text": "Hello?"})
    state = env.client.get("/api/chat/messages").json()
    assert state["handed_off"] is True and state["typing"] is False


def test_web_visitors_book_in_their_own_calendar(env):
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), LLMReply("Confirm?"),
                      tool("confirm_pending_action"), LLMReply("Booked.")]
    env.client.post("/api/chat/messages", json={"text": "Book a cleaning"})
    env.work()
    env.client.post("/api/chat/messages", json={"text": "yes"})
    env.work()
    [appointment] = booked(env)
    assert appointment.calendar == f"web:{appointment.conversation_id}"


def test_endless_tool_calls_end_in_a_safe_reply(env):
    env.llm.script = [tool("list_my_appointments") for _ in range(MAX_TOOL_ROUNDS)]
    say(env, "What appointments do I have?", "wamid.1")
    assert len(env.llm.calls) == MAX_TOOL_ROUNDS and env.llm.tools[-1] is None  # last call without tools
    assert "(512) 555-0142" in env.whatsapp.sent[-1][1]  # the technical-problem notice


def test_prompt_has_the_patients_state(env):
    say(env, "hi", "wamid.1")
    system = env.llm.calls[0][0]["content"]
    assert "Next 14 days:" in system and "cleaning: Standard cleaning (in Spanish: Limpieza dental), 60 minutes, $110" in system
    assert "phone number is known" in system


def test_confirmation_is_sent_even_if_the_model_fails_after_booking(env):
    from app.assistant.llm import LLMError

    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), LLMReply("Shall I book it?")]
    say(env, "Book me a cleaning, I'm Ana Pérez", "wamid.1")

    class FailsAfterConfirming:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                return tool("confirm_pending_action")
            raise LLMError("down")

    env.worker._assistant._llm = FailsAfterConfirming()
    say(env, "Yes", "wamid.2")
    assert len(booked(env)) == 1
    confirmation, notice = [text for _, text in env.whatsapp.sent][1:]
    assert confirmation.startswith("✅ Booked: Standard cleaning") and "technical problem" in notice


def test_confirmation_in_spanish_uses_the_exact_stored_time(env):
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), LLMReply("¿Confirma?"),
                      tool("confirm_pending_action"), LLMReply("¡Le esperamos!")]
    say(env, "Hola, quiero una limpieza dental, soy Ana Pérez", "wamid.1")
    say(env, "Sí, confirmo la cita por favor", "wamid.2")
    [appointment] = booked(env)
    confirmation = env.whatsapp.sent[1][1]
    assert confirmation.startswith("✅ Cita reservada: Limpieza dental con")
    assert schedule.local_label(appointment.starts_at, "es") in confirmation


def test_typing_stays_on_until_the_handover_reply_is_saved(env):
    """The handover is recorded during the model's turn, before its last reply: the visitor must not see silence."""
    env.client.post("/api/chat/messages", json={"text": "I want a person"})
    with env.database.write() as session:
        conversation = session.scalar(select(Conversation))
        conversation.status, conversation.handoff_at = "human", utcnow()  # as request_human does, mid-turn
    state = env.client.get("/api/chat/messages").json()
    assert state["typing"] is True and state["handed_off"] is True

    env.client.post("/api/chat/messages", json={"text": "Hello?"})  # after the handover: nobody is typing
    with env.database.write() as session:
        for message in session.scalars(select(Message).where(Message.text == "I want a person")):
            message.status = "done"
    assert env.client.get("/api/chat/messages").json()["typing"] is False


def test_repeating_the_same_proposal_does_not_block_the_confirmation(env):
    """
    Seen in a real test: the model proposed the same cancellation again in every reply, before confirming.
    Each new proposal reset its turn, so the confirmation was always "in the same turn" and the patient
    was stuck. An identical proposal keeps the original one.
    """
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), LLMReply("Shall I book it?"),
                      tool("confirm_pending_action"), LLMReply("Booked.")]
    say(env, "Book me a cleaning, I'm Ana Pérez", "wamid.1")
    say(env, "Yes", "wamid.2")
    [appointment] = booked(env)

    for number, text in enumerate(["I need to cancel my appointment", "Yes, cancel it", "yes"], start=3):
        env.llm.script = [tool("propose_cancellation", appointment_id=appointment.id),
                          tool("confirm_pending_action"), LLMReply("Please confirm.")]
        say(env, text, f"wamid.{number}")
        if number == 3:
            assert len(booked(env)) == 1  # the first message only shows the details
    assert booked(env) == []  # cancelled at the latest on the patient's second message


def test_a_different_proposal_still_needs_its_own_confirmation(env):
    slot = next_free_cleaning(env)
    env.llm.script = [tool("propose_appointment", **slot), LLMReply("Shall I book it?")]
    say(env, "Book me a cleaning, I'm Ana Pérez", "wamid.1")
    changed = {**slot, "patient_name": "Bo Li"}
    env.llm.script = [tool("propose_appointment", **changed), tool("confirm_pending_action"), LLMReply("ok")]
    say(env, "Actually it's for Bo Li, book it", "wamid.2")
    assert booked(env) == []  # the new details were not shown to the patient before confirming
