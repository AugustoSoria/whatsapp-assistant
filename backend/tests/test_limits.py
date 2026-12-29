"""Usage limits, the daily cap on the model, and the deletion of old demo data."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.assistant.llm import LLMReply
from app.config import get_settings
from app.db.models import Appointment, AppointmentSlot, Contact, Conversation, LlmUsage, Message, utcnow
from app.services import appointments, cleanup, demo_data, schedule
from app.services.limits import RateLimiter, client_ip
from app.services.usage import BudgetedLLM
from tests.conftest import FakeLLM, wa_message, wa_payload


def send(client, text="How much is a cleaning?"):
    return client.post("/api/chat/messages", json={"text": text})


def test_messages_per_minute_per_ip(env, monkeypatch):
    monkeypatch.setattr(get_settings(), "chat_messages_per_minute", 3)
    visitors = [TestClient(env.app) for _ in range(4)]  # new sessions do not get around it
    codes = [send(v).status_code for v in visitors]
    assert codes == [202, 202, 202, 429]
    response = send(visitors[0])
    assert response.status_code == 429 and int(response.headers["Retry-After"]) > 0
    assert "usage limit" in response.json()["detail"]


def test_messages_per_hour_per_session(env, monkeypatch):
    monkeypatch.setattr(get_settings(), "chat_messages_per_hour_per_session", 2)
    codes = [send(env.client).status_code for _ in range(3)]
    assert codes == [202, 202, 429]
    assert send(TestClient(env.app)).status_code == 202  # another session from the same IP still can


def test_rejected_messages_are_not_saved(env, monkeypatch):
    monkeypatch.setattr(get_settings(), "chat_messages_per_minute", 1)
    send(env.client)
    send(env.client, "second")
    assert [m.text for m in env.messages()] == ["How much is a cleaning?"]


def test_sliding_window():
    limiter = RateLimiter()
    assert limiter.hit("k", 2, 60, now=0) is None
    assert limiter.hit("k", 2, 60, now=10) is None
    assert limiter.hit("k", 2, 60, now=20) == pytest.approx(40)
    assert limiter.hit("k", 2, 60, now=61) is None  # the first one left the window


def test_client_ip_from_a_trusted_proxy_header(monkeypatch):
    class FakeRequest:
        def __init__(self, headers):
            self.headers = headers
            self.client = type("C", (), {"host": "10.0.0.1"})()

    assert client_ip(FakeRequest({"CloudFront-Viewer-Address": "1.2.3.4:5678"})) == "10.0.0.1"  # not trusted by default
    monkeypatch.setattr(get_settings(), "client_ip_header", "CloudFront-Viewer-Address")
    assert client_ip(FakeRequest({"CloudFront-Viewer-Address": "1.2.3.4:5678"})) == "1.2.3.4"
    assert client_ip(FakeRequest({"CloudFront-Viewer-Address": "[2001:db8::1]:443"})) == "2001:db8::1"
    assert client_ip(FakeRequest({})) == "10.0.0.1"


# --- Daily cap on the model ------------------------------------------------------------------------


def test_daily_token_cap_stops_calling_the_model(env):
    llm = FakeLLM(script=[LLMReply("First answer", tokens=900), LLMReply("Second answer", tokens=200)])
    env.worker._assistant._llm = BudgetedLLM(llm, env.database, daily_tokens=1000)
    send(env.client, "How much is a cleaning?")
    env.work()
    send(env.client, "And whitening?")
    env.work()
    assert len(llm.calls) == 2  # 900 used: still under the cap, so the second question goes
    send(env.client, "And crowns?")
    env.work()
    assert len(llm.calls) == 2  # 1,100 used: the third is not sent to the model
    reply = env.messages("assistant")[-1].text
    assert "usage limit for today" in reply and "(512) 555-0142" in reply


def test_usage_is_recorded_per_day(env):
    budget = BudgetedLLM(FakeLLM(script=[LLMReply("a", tokens=120), LLMReply("b", tokens=80)]), env.database, 0)
    budget.chat([])
    budget.chat([])
    with env.database.read() as session:
        [row] = session.scalars(select(LlmUsage)).all()
    assert (row.tokens, row.calls) == (200, 2)
    assert budget.used_today() == 200


# --- Deleting old demo sessions -----------------------------------------------------------------------


def age(env, conversation_id, hours):
    with env.database.write() as session:
        session.get(Conversation, conversation_id).last_activity_at = utcnow() - timedelta(hours=hours)


def test_cleanup_deletes_old_web_sessions_with_everything_they_own(env):
    now = utcnow()
    send(env.client)
    env.work()
    with env.database.write() as session:
        web = session.scalar(select(Conversation).where(Conversation.channel == "web"))
        session.add(Contact(conversation_id=web.id, name="Ana", phone="1234567", reason="test"))
        day = now.astimezone(schedule.timezone()).date() + timedelta(days=1)
        while not (found := appointments.openings(session, f"web:{web.id}", "checkup", day, now)):
            day += timedelta(days=1)
        start = found[0].start.astimezone(schedule.timezone())
        appointments.book(session, f"web:{web.id}", web.id, "checkup", start.date(), start.time(), "Ana Lee", now)
        web_id = web.id
    env.post_webhook(wa_payload(wa_message()))
    env.work()
    demo_data.seed(env.database)

    age(env, web_id, 23)
    assert cleanup.run(env.database) == 0  # not old enough yet
    age(env, web_id, 25)
    with env.database.write() as session:
        for conversation in session.scalars(select(Conversation).where(Conversation.channel != "web")):
            conversation.last_activity_at = utcnow() - timedelta(days=30)  # old, but not from the web demo
    assert cleanup.run(env.database) == 1

    with env.database.read() as session:
        assert session.get(Conversation, web_id) is None
        for model in (Message, Appointment, Contact):
            assert session.scalars(select(model).where(model.conversation_id == web_id)).all() == []
        assert session.scalars(select(AppointmentSlot)).all() == []  # the only slots were the web visitor's
        assert {c.channel for c in session.scalars(select(Conversation))} == {"whatsapp", "demo"}
