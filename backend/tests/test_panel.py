"""The panel: who sees what, who can do what, and the human reply."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import Appointment, Contact, Conversation, Message, utcnow
from app.services import appointments, demo_data, schedule
from tests.conftest import wa_message, wa_payload

PASSWORD = "correct horse battery staple"


@pytest.fixture
def seeded(env):
    demo_data.seed(env.database)
    return env


def login(client, password=PASSWORD):
    return client.post("/api/auth/login", json={"password": password})


def visitor_with_chat(env, text="Hi, I'm a visitor"):
    client = TestClient(env.app)
    client.post("/api/chat/messages", json={"text": text})
    env.work()
    return client


def whatsapp_conversation(env):
    env.post_webhook(wa_payload(wa_message(text="Real patient question", phone="5491199998888")))
    env.work()
    with env.database.read() as session:
        return session.scalar(select(Conversation).where(Conversation.channel == "whatsapp"))


def names(client):
    return {c["name"] for c in client.get("/api/panel/conversations").json()}


# --- Privacy --------------------------------------------------------------------------------


def test_visitor_sees_fictional_data_and_only_their_own_session(seeded):
    real = whatsapp_conversation(seeded)
    me = visitor_with_chat(seeded, "My question")
    other = visitor_with_chat(seeded, "Someone else's question")

    listed = me.get("/api/panel/conversations").json()
    assert {c["channel"] for c in listed} == {"demo", "web"}
    [own] = [c for c in listed if c["channel"] == "web"]
    assert own["is_own"] and own["name"] == "You (this browser)" and own["last_message"] != "Someone else's question"
    assert "Maria Lopez" in names(me)

    # Neither the WhatsApp conversation nor the other visitor's, not even by guessing the ID.
    other_id = next(c["id"] for c in other.get("/api/panel/conversations").json() if c["is_own"])
    for hidden in (real.id, other_id):
        assert me.get(f"/api/panel/conversations/{hidden}/messages").status_code == 404
        assert me.post(f"/api/panel/conversations/{hidden}/reply", json={"text": "hi"}).status_code == 404
        assert me.post(f"/api/panel/conversations/{hidden}/reactivate").status_code == 404


def test_visitor_without_a_session_sees_only_fictional_data(seeded):
    whatsapp_conversation(seeded)
    anonymous = TestClient(seeded.app)
    assert {c["channel"] for c in anonymous.get("/api/panel/conversations").json()} == {"demo"}
    assert {c["name"] for c in anonymous.get("/api/panel/contacts").json()} == {"Priya Shah"}


def test_admin_sees_real_conversations(seeded):
    real = whatsapp_conversation(seeded)
    visitor_with_chat(seeded)
    admin = TestClient(seeded.app)
    assert login(admin).status_code == 204
    listed = admin.get("/api/panel/conversations").json()
    assert {c["channel"] for c in listed} == {"demo", "web", "whatsapp"}
    messages = admin.get(f"/api/panel/conversations/{real.id}/messages").json()
    assert messages[0]["text"] == "Real patient question"


def test_contacts_and_appointments_follow_the_same_rules(seeded):
    real = whatsapp_conversation(seeded)
    now = utcnow()
    with seeded.database.write() as session:
        session.add(Contact(conversation_id=real.id, name="Real Person", phone="5491199998888", reason="Private"))
        day = now.astimezone(schedule.timezone()).date() + timedelta(days=1)
        while not (found := appointments.openings(session, "live", "checkup", day, now)):
            day += timedelta(days=1)
        start = found[0].start.astimezone(schedule.timezone())
        appointments.book(session, "live", real.id, "checkup", start.date(), start.time(), "Real Person", now)

    visitor = visitor_with_chat(seeded)
    assert "Real Person" not in {c["name"] for c in visitor.get("/api/panel/contacts").json()}
    visible = visitor.get("/api/panel/appointments").json()
    assert visible and {a["source"] for a in visible} == {"fictional"}
    assert "Real Person" not in {a["patient_name"] for a in visible}

    admin = TestClient(seeded.app)
    login(admin)
    assert "Real Person" in {c["name"] for c in admin.get("/api/panel/contacts").json()}
    assert "whatsapp" in {a["source"] for a in admin.get("/api/panel/appointments").json()}


def test_fictional_appointments_match_the_hours_the_assistant_will_not_offer(seeded):
    now = utcnow()
    today = now.astimezone(schedule.timezone()).date()
    with seeded.database.read() as session:
        for fictional in demo_data.appointments(today, 7, now)[:40]:
            day = fictional.starts_at.astimezone(schedule.timezone()).date()
            offered = appointments.openings(session, "live", "checkup", day, now, fictional.dentist)
            assert fictional.starts_at not in {o.start for o in offered}


# --- Acting on a conversation ---------------------------------------------------------------------


def test_fictional_conversations_are_read_only_for_everyone(seeded):
    admin = TestClient(seeded.app)
    login(admin)
    demo = next(c for c in admin.get("/api/panel/conversations").json() if c["channel"] == "demo")
    assert demo["can_act"] is False
    for client in (admin, TestClient(seeded.app)):
        assert client.post(f"/api/panel/conversations/{demo['id']}/reply", json={"text": "spam"}).status_code == 403
        assert client.post(f"/api/panel/conversations/{demo['id']}/reactivate").status_code == 403


def test_visitor_replies_as_staff_in_their_own_chat(seeded):
    me = visitor_with_chat(seeded)
    calls = len(seeded.llm.calls)
    own = next(c for c in me.get("/api/panel/conversations").json() if c["is_own"])
    assert own["can_act"]
    assert me.post(f"/api/panel/conversations/{own['id']}/reply", json={"text": "Hi, Laura from the front desk"}).status_code == 202
    seeded.work()

    state = me.get("/api/chat/messages").json()
    assert state["messages"][-1]["role"] == "staff" and state["handed_off"] is True
    me.post("/api/chat/messages", json={"text": "Thanks Laura"})
    seeded.work()
    assert len(seeded.llm.calls) == calls  # the assistant stays quiet while a person handles it

    assert me.post(f"/api/panel/conversations/{own['id']}/reactivate").status_code == 204
    assert me.post(f"/api/panel/conversations/{own['id']}/reactivate").status_code == 409
    me.post("/api/chat/messages", json={"text": "How much is a cleaning?"})
    seeded.work()
    assert len(seeded.llm.calls) == calls + 1
    history = [m["content"] for m in seeded.llm.calls[-1][1:]]
    assert "(Message from the clinic's team) Hi, Laura from the front desk" in history


def test_admin_reply_is_sent_over_whatsapp(seeded):
    real = whatsapp_conversation(seeded)
    admin = TestClient(seeded.app)
    login(admin)
    admin.post(f"/api/panel/conversations/{real.id}/reply", json={"text": "Hello from the clinic"})
    seeded.work()
    recipient, text = seeded.whatsapp.sent[-1]
    assert (recipient.phone, text) == ("5491199998888", "Hello from the clinic")
    messages = admin.get(f"/api/panel/conversations/{real.id}/messages").json()
    assert (messages[-1]["role"], messages[-1]["status"]) == ("staff", "sent")


@pytest.mark.parametrize("text", ["", "   ", "x" * 2001])
def test_invalid_reply_is_rejected(seeded, text):
    me = visitor_with_chat(seeded)
    own = next(c for c in me.get("/api/panel/conversations").json() if c["is_own"])
    assert me.post(f"/api/panel/conversations/{own['id']}/reply", json={"text": text}).status_code == 422


# --- Login -------------------------------------------------------------------------------------------


def test_login_sets_a_strict_http_only_cookie_and_logout_ends_it(seeded):
    admin = TestClient(seeded.app)
    response = login(admin)
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert admin.get("/api/auth/me").json() == {"admin": True, "login_available": True}
    token = admin.cookies.get("admin_session")
    admin.post("/api/auth/logout")
    assert admin.get("/api/auth/me").json()["admin"] is False
    copied = TestClient(seeded.app)
    copied.cookies.set("admin_session", token)  # a copied cookie stops working too: the server forgot the token
    assert copied.get("/api/auth/me").json()["admin"] is False


def test_wrong_password_and_forged_cookie_are_rejected(seeded):
    client = TestClient(seeded.app)
    assert login(client, "wrong password").status_code == 401
    client.cookies.set("admin_session", "forged")
    assert client.get("/api/auth/me").json()["admin"] is False
    whatsapp_conversation(seeded)
    assert "whatsapp" not in {c["channel"] for c in client.get("/api/panel/conversations").json()}


def test_login_attempts_are_limited(seeded):
    client = TestClient(seeded.app)
    codes = [login(client, f"guess {i}").status_code for i in range(6)]
    assert codes == [401] * 5 + [429]
    assert login(client).status_code == 429  # even the right password waits


def test_expired_admin_session_is_rejected(seeded):
    admin = TestClient(seeded.app)
    login(admin)
    from app.db.models import AdminSession

    with seeded.database.write() as session:
        for row in session.scalars(select(AdminSession)):
            row.expires_at = utcnow() - timedelta(seconds=1)
    assert admin.get("/api/auth/me").json()["admin"] is False


# --- Fictional data ---------------------------------------------------------------------------------


def test_seed_runs_once_a_day(seeded):
    def times():
        with seeded.database.read() as session:
            return session.scalars(select(Message.sent_at).where(Message.channel == "demo").order_by(Message.id)).all()

    with seeded.database.read() as session:
        first = session.scalars(select(Conversation.id).where(Conversation.channel == "demo")).all()
    before = times()
    demo_data.seed(seeded.database)
    assert times() == before  # less than a day old: left as it was
    with seeded.database.write() as session:
        for message in session.scalars(select(Message).where(Message.channel == "demo")):
            message.sent_at -= timedelta(days=2)
    demo_data.seed(seeded.database)
    with seeded.database.read() as session:
        newest = max(session.scalars(select(Message.sent_at).where(Message.channel == "demo")))
        assert utcnow() - newest < timedelta(hours=1)  # written again, with fresh times
        assert session.query(Conversation).filter(Conversation.channel == "demo").count() == len(first)
        assert session.query(Message).filter(Message.channel == "demo").count() == sum(
            len(c["messages"]) for c in demo_data.CONVERSATIONS
        )


def test_fictional_conversations_are_never_answered(seeded):
    seeded.work()
    assert seeded.llm.calls == []
    assert seeded.worker.due_conversations() == []
