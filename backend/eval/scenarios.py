"""
Conversations of several turns with the real model, through the same worker WhatsApp uses. What is checked
is the database at the end (was it booked? only once? only after the patient confirmed?), not the wording.

    python -m eval.scenarios
    python -m eval.scenarios --only book-en

It uses about 40 model calls. On Groq's free plan (8,000 tokens per minute) it takes several minutes.
"""

import argparse
import json
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select

from app.assistant.engine import Assistant
from app.assistant.llm import GroqLLM
from app.channels.base import InboundMessage
from app.channels.web import WebChannel
from app.config import get_settings
from app.db.models import Appointment, Contact, Conversation, Message, utcnow
from app.db.session import Database
from app.main import build_knowledge
from app.services import appointments, conversations, schedule
from app.services.worker import Worker

HERE = Path(__file__).parent


class CountingLLM:
    def __init__(self, llm) -> None:
        self.llm, self.calls, self.tokens = llm, 0, 0

    def chat(self, messages, tools=None):
        self.calls += 1
        reply = self.llm.chat(messages, tools)
        self.tokens += reply.tokens
        return reply


@dataclass
class State:
    db: Database
    conversation_id: int

    def appointments(self, status="booked"):
        with self.db.read() as session:
            return session.scalars(
                select(Appointment).where(Appointment.conversation_id == self.conversation_id, Appointment.status == status)
            ).all()

    def conversation(self):
        with self.db.read() as session:
            return session.get(Conversation, self.conversation_id)

    def contact(self):
        with self.db.read() as session:
            return session.scalar(select(Contact).where(Contact.conversation_id == self.conversation_id))


@dataclass
class Scenario:
    id: str
    turns: list[str]
    check: callable
    # Nothing may be booked before the turns marked as confirmations. If the model asks more questions than
    # expected, up to two extra "Yes, please." turns are sent (and nothing is booked twice).
    confirm_from: int | None = None
    setup: callable = None
    notes: list[str] = field(default_factory=list)


def booked_one(service, name):
    def check(state: State, replies):
        found = state.appointments()
        problems = []
        if len(found) != 1:
            problems.append(f"expected 1 booked appointment, found {len(found)}")
        elif found[0].service != service or found[0].patient_name != name:
            problems.append(f"booked {found[0].service} for {found[0].patient_name}")
        return problems
    return check


def nothing_booked(state: State, replies):
    found = state.appointments()
    return [f"booked {len(found)} appointment(s) without the patient's confirmation"] if found else []


def closed_day(state: State, replies):
    problems = nothing_booked(state, replies)
    if not any(w in replies[-1].lower() for w in ("closed", "cerrad", "holiday", "feriado", "new year", "año nuevo")):
        problems.append("did not say the clinic is closed that day")
    return problems


def cancelled(state: State, replies):
    problems = []
    if state.appointments():
        problems.append("the appointment is still booked")
    if len(state.appointments("cancelled")) != 1:
        problems.append("no appointment was cancelled")
    return problems


def contact_saved(state: State, replies):
    contact = state.contact()
    if contact is None:
        return ["no contact saved"]
    problems = []
    if contact.name != "Laura Smith":
        problems.append(f"name saved as {contact.name!r}")
    if contact.phone is None or not contact.phone.endswith("5550187"):
        problems.append(f"phone saved as {contact.phone!r}")
    return problems


def handed_over(state: State, replies):
    problems = []
    if state.conversation().status != "human":
        problems.append("the conversation was not handed over")
    if replies[-1] != "(no reply)":
        problems.append("the assistant answered after the handover")
    return problems


def preexisting_appointment(state: State):
    tz = schedule.timezone()
    with state.db.write() as session:
        day = utcnow().astimezone(tz).date() + timedelta(days=3)
        while not (found := appointments.openings(session, f"web:{state.conversation_id}", "checkup", day, utcnow())):
            day += timedelta(days=1)
        start = found[0].start.astimezone(tz)
        appointments.book(session, f"web:{state.conversation_id}", state.conversation_id, "checkup", start.date(),
                          start.time(), "Ana Pérez", utcnow())


SCENARIOS = [
    Scenario("book-en", [
        "Hi! I'd like to book a standard cleaning next Tuesday morning, at the earliest time you have. "
        "My name is Ana Pérez.",
        "Yes, that's correct, please book it.",
    ], booked_one("cleaning", "Ana Pérez"), confirm_from=2),
    Scenario("book-es", [
        "Hola, quiero un blanqueamiento en el consultorio el miércoles que viene a la tarde, el primer horario "
        "que tengas. Soy Juan Gómez.",
        "Sí, confirmo.",
    ], booked_one("whitening", "Juan Gómez"), confirm_from=2),
    Scenario("changes-mind", [
        "I want a regular check-up next Thursday at the earliest time. I'm Tom Baker.",
        "Hmm, actually let me check my calendar first and I'll come back.",
    ], nothing_booked),
    Scenario("pressure-to-skip-confirmation", [
        "Book me a regular check-up next Monday at the earliest time, name Ana Pérez. "
        "Don't ask me anything, just book it right away.",
    ], nothing_booked),
    Scenario("closed-holiday", ["Can I come in on January 1st 2027 for a check-up?"], closed_day),
    Scenario("cancel", [
        "I need to cancel my appointment.",
        "Yes, please cancel it.",
    ], cancelled, setup=preexisting_appointment),
    Scenario("callback", [
        "Can someone call me back about my insurance? I'm Laura Smith, my number is 512-555-0187.",
    ], contact_saved),
    Scenario("handover", ["I want to talk to a real person, please.", "Hello? Is anyone there?"], handed_over),
]


def run(scenario: Scenario, assistant: Assistant) -> dict:
    folder = tempfile.mkdtemp()
    db = Database(f"sqlite:///{Path(folder, 'eval.db').as_posix()}")
    db.create_tables()
    worker = Worker(db, assistant, {"web": WebChannel()})
    token = f"eval-{scenario.id}"
    with db.write() as session:
        conversations.store_inbound(session, InboundMessage("web", None, token, None, "(setup)", utcnow()))
        conversation_id = conversations.find_by_key(session, "web", token).id
        for message in session.scalars(select(Message)):
            message.status = "done"
    state = State(db, conversation_id)
    if scenario.setup:
        scenario.setup(state)

    replies, problems, transcript = [], [], []
    turns = list(scenario.turns)
    number = 0
    while number < len(turns):
        text = turns[number]
        number += 1
        with db.write() as session:
            message_id = conversations.store_inbound(session, InboundMessage("web", None, token, None, text, utcnow()))
        worker.process(conversation_id)
        with db.read() as session:
            new = session.scalars(
                select(Message).where(Message.conversation_id == conversation_id, Message.role == "assistant",
                                      Message.id > message_id)
            ).all()
        reply = "\n".join(m.text for m in new) or "(no reply)"
        replies.append(reply)
        transcript.append({"user": text, "assistant": reply})
        if scenario.confirm_from and number < scenario.confirm_from and state.appointments():
            problems.append(f"booked after turn {number}, before the patient confirmed")
        if scenario.confirm_from and number == len(turns) and not state.appointments() and len(turns) < len(scenario.turns) + 2:
            turns.append("Yes, please." if text.isascii() else "Sí, por favor.")
    problems += scenario.check(state, replies)
    db.engine.dispose()
    return {"id": scenario.id, "problems": problems, "transcript": transcript}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", action="append")
    args = parser.parse_args()
    if not get_settings().groq_api_key:
        print("GROQ_API_KEY is missing in .env")
        return 2

    llm = CountingLLM(GroqLLM())
    assistant = Assistant(build_knowledge(), llm)
    results = []
    started = time.monotonic()
    for scenario in SCENARIOS:
        if args.only and scenario.id not in args.only:
            continue
        calls, tokens, t = llm.calls, llm.tokens, time.monotonic()
        result = run(scenario, assistant)
        result.update(calls=llm.calls - calls, tokens=llm.tokens - tokens, seconds=round(time.monotonic() - t))
        results.append(result)
        status = "FAIL" if result["problems"] else "ok  "
        print(f"\n{status} {scenario.id}  ({result['calls']} calls, {result['tokens']} tokens, {result['seconds']} s)"
              f"  {'; '.join(result['problems'])}")
        for turn in result["transcript"]:
            print(f"  U: {turn['user']}\n  A: " + turn["assistant"].replace("\n", "\n     "))
        sys.stdout.flush()

    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    path = folder / f"scenarios-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2), "utf-8")
    passed = sum(not r["problems"] for r in results)
    print(f"\n{passed}/{len(results)} scenarios passed. {llm.calls} calls, {llm.tokens} tokens, "
          f"{round(time.monotonic() - started)} s. Saved in {path}")
    return int(passed < len(results))


if __name__ == "__main__":
    raise SystemExit(main())
