import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app.db.models import Conversation
from app.services.worker import Worker


def send(client, text):
    return client.post("/api/chat/messages", json={"text": text})


def state(client, after=0):
    return client.get("/api/chat/messages", params={"after": after}).json()


def test_question_and_answer(env):
    assert send(env.client, "How much is a cleaning?").status_code == 202
    assert state(env.client)["typing"] is True
    env.work()
    result = state(env.client)
    assert [m["role"] for m in result["messages"]] == ["user", "assistant"] and result["typing"] is False
    assert state(env.client, after=result["messages"][-1]["id"])["messages"] == []


def test_messages_sent_in_a_row_get_one_answer(env):
    for text in ["hi", "quick question", "how much is a cleaning?"]:
        send(env.client, text)
    env.work()
    assert len(env.llm.calls) == 1
    assert env.llm.calls[0][-1]["content"] == "hi\nquick question\nhow much is a cleaning?"


def test_history_reaches_the_model_without_canned_notices(env):
    from app.assistant.llm import LLMError

    env.llm.error = LLMError("down")
    send(env.client, "How much is a cleaning?")
    env.work()
    env.llm.error = None
    send(env.client, "And a whitening?")
    env.work()
    assert [m["content"] for m in env.llm.calls[-1][1:]] == ["How much is a cleaning?", "And a whitening?"]


def test_visitors_cannot_see_each_other(env):
    send(env.client, "My private question")
    with TestClient(env.app) as other:
        assert state(other)["messages"] == []
        other.cookies.set("session", "guessed")
        assert state(other)["messages"] == []


def test_token_not_issued_by_the_server_is_replaced(env):
    env.client.cookies.set("session", "chosen-by-the-visitor")
    cookie = send(env.client, "Hello there").headers["set-cookie"]
    assert "chosen-by-the-visitor" not in cookie and "HttpOnly" in cookie
    with env.database.read() as session:
        assert session.query(Conversation).one().user_key != "chosen-by-the-visitor"


def test_reset_starts_an_empty_conversation(env):
    send(env.client, "Hello there")
    env.client.post("/api/chat/reset")
    assert state(env.client)["messages"] == []


@pytest.mark.parametrize("text", ["", "   ", "x" * 1001])
def test_invalid_text_is_rejected(env, text):
    assert send(env.client, text).status_code == 422


def test_unexpected_failure_is_retried_and_not_lost(env, monkeypatch):
    send(env.client, "How much is a cleaning?")
    monkeypatch.setattr(env.worker._assistant, "respond", lambda **_: 1 / 0)
    env.work()
    [message] = env.messages()
    assert (message.status, message.attempts) == ("pending", 1)
    assert env.worker.due_conversations() == []  # waits before trying again


def test_message_that_keeps_failing_is_given_up(env, monkeypatch):
    from app.db.models import Message, utcnow

    send(env.client, "How much is a cleaning?")
    monkeypatch.setattr(env.worker._assistant, "respond", lambda **_: 1 / 0)
    for _ in range(6):
        with env.database.write() as session:
            for message in session.query(Message).filter_by(status="pending"):
                message.next_attempt_at = utcnow()
        env.work()
    [message] = env.messages()
    assert (message.status, message.attempts) == ("failed", 4)
    assert state(env.client)["typing"] is False


def test_background_loop_handles_conversations_in_parallel_and_survives_a_restart(env):
    """Messages saved while no worker was running are answered by the next one."""
    for i in range(3):
        with TestClient(env.app) as visitor:
            send(visitor, f"Question number {i}")
    answer = env.llm.chat

    def slow(messages, tools=None):
        time.sleep(0.3)
        return answer(messages, tools)

    env.llm.chat = slow

    async def run():
        worker = Worker(env.database, env.worker._assistant, env.worker._channels)
        task = asyncio.create_task(worker.run())
        started = time.monotonic()
        while len(env.messages("assistant")) < 3 and time.monotonic() - started < 5:
            await asyncio.sleep(0.02)
        task.cancel()
        await worker.stop()
        return time.monotonic() - started

    assert asyncio.run(run()) < 0.85  # one after another would take 0.9 s
    assert len(env.messages("assistant")) == 3 and len(env.llm.calls) == 3
