import os

# Set before importing the app, so the tests never use the real .env credentials.
os.environ.update(
    GROQ_API_KEY="",
    WHATSAPP_PHONE_NUMBER_ID="PHONE_ID",
    WHATSAPP_ACCESS_TOKEN="test-token",
    WHATSAPP_APP_SECRET="test-secret",
    WHATSAPP_VERIFY_TOKEN="test-verify",
    TWILIO_ACCOUNT_SID="AC_test",
    TWILIO_AUTH_TOKEN="twilio-test-token",
    TWILIO_WHATSAPP_FROM="whatsapp:+14155238886",
    TWILIO_WEBHOOK_URL="https://demo.example.com/webhooks/twilio",
    # Hash of "correct horse battery staple".
    ADMIN_PASSWORD_HASH="scrypt:16384:8:1:+Jq4ikWuC4jDQita6kr4zw==:PzKskkU5t/DUgnuCxnCI/nxPvAkM05xQEcAtNzdUTaVRvwDoBgc2oM7FYeg+YiRlGFi4l0+hNAVERAYVjUGdBw==",
)

import hashlib
import hmac
import json
import time
from dataclasses import dataclass, field

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import auth, chat, panel, twilio_webhook, webhook
from app.assistant.engine import Assistant
from app.assistant.llm import LLMReply
from app.channels.base import Recipient
from app.channels.web import WebChannel
from app.config import get_settings
from app.db.models import Message
from app.db.session import Database
from app.knowledge.chunker import load_directory
from app.knowledge.search import KnowledgeBase
from app.services.worker import Worker


class FakeEmbedder:
    """No semantic signal: the tests rely on keywords only, and never download the model."""

    def embed_passages(self, texts):
        return np.zeros((len(texts), 2))

    def embed_query(self, text):
        return np.zeros(2)


@dataclass
class FakeLLM:
    """Answers `answer`, unless `script` has replies (LLMReply) waiting: those go first, in order."""

    calls: list = field(default_factory=list)
    tools: list = field(default_factory=list)
    answer: str = "A standard cleaning costs $110."
    error: Exception | None = None
    script: list = field(default_factory=list)

    def chat(self, messages, tools=None):
        self.calls.append(list(messages))
        self.tools.append(tools)
        if self.error:
            raise self.error
        return self.script.pop(0) if self.script else LLMReply(self.answer)


@dataclass
class FakeWhatsApp:
    name: str = "whatsapp"
    sent: list[tuple[Recipient, str]] = field(default_factory=list)
    errors: list[Exception] = field(default_factory=list)

    def send_text(self, recipient, text):
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((recipient, text))
        return f"wamid.out{len(self.sent)}"

    def show_typing(self, external_id):
        pass


@dataclass
class Env:
    """The real app with a fake model and a fake WhatsApp. The worker runs only when `work()` is called."""

    client: TestClient
    app: FastAPI
    database: Database
    worker: Worker
    llm: FakeLLM
    whatsapp: FakeWhatsApp
    twilio: FakeWhatsApp

    def work(self):
        for conversation_id in self.worker.due_conversations():
            self.worker.process(conversation_id)

    def post_webhook(self, payload, secret="test-secret"):
        body = json.dumps(payload).encode()
        signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return self.client.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": signature})

    def messages(self, role=None):
        with self.database.read() as session:
            rows = session.scalars(select(Message).order_by(Message.id)).all()
        return [m for m in rows if role in (None, m.role)]


@pytest.fixture
def env(tmp_path):
    database = Database(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    database.create_tables()
    llm, whatsapp = FakeLLM(), FakeWhatsApp()
    knowledge = KnowledgeBase(load_directory(get_settings().knowledge_dir), FakeEmbedder())
    twilio = FakeWhatsApp(name="twilio")
    worker = Worker(
        database, Assistant(knowledge, llm), {"web": WebChannel(), "whatsapp": whatsapp, "twilio": twilio}
    )
    app = FastAPI()
    for router in (webhook.router, twilio_webhook.router, chat.router, panel.router, auth.router):
        app.include_router(router)
    app.state.database, app.state.worker = database, worker
    with TestClient(app) as client:
        yield Env(client, app, database, worker, llm, whatsapp, twilio)
    database.engine.dispose()


def wa_message(id="wamid.1", text="How much is a cleaning?", phone="5491100000001", user_id=None, age=0, **extra):
    message = {"id": id, "timestamp": str(int(time.time()) - age), "type": "text", "text": {"body": text}, **extra}
    if phone:
        message["from"] = phone
    if user_id:
        message["from_user_id"] = user_id
    return message


def wa_payload(*messages, statuses=(), phone_number_id="PHONE_ID"):
    contacts = []
    for m in messages:
        contact = {"profile": {"name": "Ana"}}
        if "from" in m:
            contact["wa_id"] = m["from"]
        if "from_user_id" in m:
            contact["user_id"] = m["from_user_id"]
        contacts.append(contact)
    value = {
        "messaging_product": "whatsapp",
        "metadata": {"phone_number_id": phone_number_id},
        "contacts": contacts,
        "messages": list(messages),
        "statuses": list(statuses),
    }
    return {"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": value}]}]}


@pytest.fixture(autouse=True)
def fresh_rate_limits():
    """The limiter lives in memory for the whole process: each test starts with no recorded uses."""
    from app.services.limits import limiter

    limiter.reset()
    yield
    limiter.reset()
