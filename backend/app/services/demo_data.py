"""
Fictional data for the public panel: a few conversations, contacts and a week of other patients'
appointments. Visitors see this plus their own session, never real WhatsApp conversations.
"""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import delete, func, select

from app.db.models import Contact, Conversation, Message, utcnow
from app.db.session import Database
from app.services import schedule
from app.services.schedule import DENTISTS, SERVICES, SLOT

CHANNEL = "demo"

# (role, text, minutes before now). Phone numbers use the 555-01xx range, reserved for fiction.
CONVERSATIONS = [
    {
        "key": "demo-1", "name": "Maria Lopez", "phone": "+15125550111", "language": "es", "status": "bot",
        "messages": [
            ("user", "Hola, ¿cuánto cuesta una limpieza?", 190),
            ("assistant", "Una limpieza dental estándar cuesta $110 y dura 60 minutos. ¿Le gustaría reservar una cita?", 189),
            ("user", "Sí, el jueves a la mañana. Soy Maria Lopez.", 186),
            ("assistant", "Tengo libre el jueves a las 9:00 a. m. con la Dra. Elena Marsh. Todavía no está reservada: ¿la confirmo?", 185),
            ("user", "Sí, confirmo", 183),
            ("assistant", "✅ Cita reservada: Limpieza dental con Dr. Elena Marsh el jueves a las 9:00 a. m., a nombre de Maria Lopez.", 183),
        ],
    },
    {
        "key": "demo-2", "name": "James Carter", "phone": "+15125550122", "language": "en", "status": "human",
        "handoff_reason": "Wants to discuss a billing question with a person",
        "messages": [
            ("user", "Hi, I was charged twice for my last visit", 75),
            ("assistant", "I'm sorry about that. I've passed your conversation to our team: a team member will reply "
                          "here during opening hours (Monday to Thursday 8 AM to 6 PM, Friday 8 AM to 3 PM, Saturday "
                          "9 AM to 1 PM). If it's urgent, call (512) 555-0142.", 74),
            ("staff", "Hi James, this is Laura from the front desk. I can see the duplicate charge and I've refunded "
                      "it. It should show up in 3 to 5 business days.", 40),
            ("user", "Great, thank you!", 38),
        ],
    },
    {
        "key": "demo-3", "name": "Priya Shah", "phone": "+15125550133", "language": "en", "status": "bot",
        "contact": ("Priya Shah", "+15125550133", "Questions about clear aligners for her son"),
        "messages": [
            ("user", "Do you do braces for teenagers?", 30),
            ("assistant", "We don't offer metal braces, but we do offer clear aligners, from $3,200. The aligner "
                          "consultation costs $50, deducted if you go ahead.", 29),
            ("user", "Can someone call me to explain? I'm Priya Shah", 27),
            ("assistant", "Of course. I've saved your details, and our team will call you during opening hours.", 26),
        ],
    },
    {
        "key": "demo-4", "name": "Daniel Kim", "phone": "+15125550144", "language": "en", "status": "bot",
        "messages": [
            ("user", "Do you treat TMJ?", 12),
            ("assistant", "I'm sorry, I don't have information about TMJ treatment. Please call (512) 555-0142 or "
                          "write to hello@quillwaterdental.example and our team will help you.", 11),
            ("user", "[audio]", 9),
            ("assistant", "Thanks for your message! I can only read text for now, so I can't open audio, images or "
                          "files. Could you type your question?", 9),
        ],
    },
]

PATIENT_NAMES = ["Olivia Reed", "Lucas Moreno", "Emma Davis", "Noah Patel", "Sofia Garcia", "Ethan Brooks",
                 "Ava Nguyen", "Mateo Rossi", "Mia Johnson", "Leo Martins", "Chloe Wilson", "Diego Torres"]
# The fictional appointments fill one-hour blocks (children's check-ups are shown in them too).
_SERVICE_BY_DENTIST = {"marsh": ["cleaning", "new_patient_exam"], "tran": ["cleaning", "new_patient_exam"], "nair": ["child_checkup"]}


def seed(database: Database) -> None:
    """Writes the fictional conversations again, with times relative to now. Runs at start and once a day."""
    now = utcnow()
    with database.write() as session:
        newest = session.scalar(
            select(func.max(Message.sent_at)).join(Conversation).where(Conversation.channel == CHANNEL)
        )
        if newest is not None and now - newest < timedelta(hours=24):
            return
        session.execute(delete(Conversation).where(Conversation.channel == CHANNEL))
        for item in CONVERSATIONS:
            last = min(minutes for _, _, minutes in item["messages"])
            conversation = Conversation(
                channel=CHANNEL, user_key=item["key"], phone=item["phone"], display_name=item["name"],
                language=item["language"], status=item["status"], handoff_reason=item.get("handoff_reason"),
                handoff_at=now - timedelta(minutes=74) if item["status"] == "human" else None,
                last_activity_at=now - timedelta(minutes=last),
            )
            session.add(conversation)
            session.flush()
            for role, text, minutes in item["messages"]:
                session.add(Message(
                    conversation_id=conversation.id, channel=CHANNEL, role=role, text=text,
                    kind="text" if text != "[audio]" else "audio",
                    status="done" if role == "user" else "read", sent_at=now - timedelta(minutes=minutes),
                ))
            if contact := item.get("contact"):
                name, phone, reason = contact
                session.add(Contact(conversation_id=conversation.id, name=name, phone=phone, reason=reason))


@dataclass(frozen=True)
class FictionalAppointment:
    starts_at: datetime
    ends_at: datetime
    dentist: str
    service: str
    patient_name: str


def appointments(first_day: date, days: int, now: datetime) -> list[FictionalAppointment]:
    """
    The other patients' appointments: the same hours that schedule.taken_by_demo_patients blocks for
    everyone, so the panel and the availability the assistant offers always agree.
    """
    from app.services.appointments import to_utc

    found = []
    for offset in range(days):
        day = first_day + timedelta(days=offset)
        hours = schedule.opening_hours(day)
        if hours is None:
            continue
        for key, dentist in DENTISTS.items():
            if day.weekday() not in dentist.weekdays:
                continue
            start, closes = to_utc(day, hours[0]), to_utc(day, hours[1])
            while start + SLOT <= closes:
                if schedule.taken_by_demo_patients(key, start) and start.astimezone(schedule.timezone()).minute == 0:
                    end = min(start + 2 * SLOT, closes)
                    if start > now:
                        seed_value = hashlib.sha256(f"{key}:{start.isoformat()}".encode()).digest()
                        options = _SERVICE_BY_DENTIST[key]
                        found.append(FictionalAppointment(
                            start, end, key, options[seed_value[1] % len(options)],
                            PATIENT_NAMES[seed_value[2] % len(PATIENT_NAMES)],
                        ))
                start += SLOT
    return sorted(found, key=lambda a: a.starts_at)


def service_name(key: str) -> str:
    return SERVICES[key].name
