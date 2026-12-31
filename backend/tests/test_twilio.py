"""WhatsApp through Twilio: the same assistant behind another provider's webhook."""

from urllib.parse import urlencode

import pytest
from twilio.base.exceptions import TwilioRestException
from twilio.request_validator import RequestValidator

from app.channels.base import PermanentSendError, Recipient, TemporarySendError
from app.channels.twilio import TwilioChannel, parse_inbound

URL = "https://demo.example.com/webhooks/twilio"
TOKEN = "twilio-test-token"
SANDBOX = "whatsapp:+14155238886"


def inbound(sid="SM1", body="How much is a cleaning?", phone="5491122223333", **extra):
    return {"MessageSid": sid, "AccountSid": "AC_test", "From": f"whatsapp:+{phone}", "To": SANDBOX,
            "Body": body, "NumMedia": "0", "ProfileName": "Ana", "WaId": phone, **extra}


def post(env, params, url=URL, token=TOKEN, path="/webhooks/twilio", signature=None):
    signature = signature if signature is not None else RequestValidator(token).compute_signature(url, params)
    return env.client.post(path, content=urlencode(params),
                           headers={"Content-Type": "application/x-www-form-urlencoded", "X-Twilio-Signature": signature})


def test_signed_message_is_answered_through_twilio(env):
    response = post(env, inbound())
    assert response.status_code == 200 and response.headers["content-type"].startswith("text/xml")
    assert "<Response></Response>" in response.text  # Twilio itself sends nothing
    assert env.twilio.sent == []  # answered in the background
    env.work()
    [(recipient, text)] = env.twilio.sent
    assert recipient.phone == "5491122223333" and text == "A standard cleaning costs $110."
    assert env.whatsapp.sent == []


@pytest.mark.parametrize(
    "case",
    ["no signature", "wrong token", "public URL differs", "tampered body", "garbage"],
)
def test_bad_signatures_are_rejected(env, case):
    params = inbound()
    if case == "no signature":
        response = post(env, params, signature="")
    elif case == "wrong token":
        response = post(env, params, token="other")
    elif case == "public URL differs":
        # What a server behind a tunnel would compute with the URL it sees instead of the public one.
        response = post(env, params, url="http://localhost:8000/webhooks/twilio")
    elif case == "tampered body":
        signature = RequestValidator(TOKEN).compute_signature(URL, params)
        response = post(env, {**params, "Body": "something else"}, signature=signature)
    else:
        response = post(env, params, signature=("ñ" * 10).encode())
    assert response.status_code == 403
    assert env.messages() == []


def test_without_an_auth_token_everything_is_rejected(env, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "twilio_auth_token", "")
    assert post(env, inbound(), token="").status_code == 403


def test_repeated_message_is_answered_once(env):
    for _ in range(3):
        assert post(env, inbound()).status_code == 200
    env.work()
    assert len(env.twilio.sent) == 1 and len(env.llm.calls) == 1


@pytest.mark.parametrize(
    "extra, kind",
    [
        ({"NumMedia": "1", "MediaContentType0": "audio/ogg", "Body": ""}, "audio"),
        ({"NumMedia": "1", "MediaContentType0": "image/jpeg", "Body": "look at this"}, "image"),
        ({"NumMedia": "1", "MediaContentType0": "application/pdf", "Body": ""}, "document"),
        ({"Latitude": "30.26", "Longitude": "-97.74", "Body": ""}, "location"),
    ],
)
def test_media_gets_the_text_only_notice(env, extra, kind):
    post(env, inbound(**extra))
    env.work()
    assert env.messages("user")[0].kind == kind
    assert "only read text" in env.twilio.sent[0][1] and env.llm.calls == []


def test_messages_to_another_number_are_ignored(env):
    assert post(env, inbound(To="whatsapp:+15550001111")).status_code == 200
    assert env.messages() == []


def test_twilio_and_meta_conversations_are_separate(env):
    """The same person on both providers gets two conversations, each answered through its own channel."""
    from tests.conftest import wa_message, wa_payload

    post(env, inbound(phone="5491100000001"))
    env.post_webhook(wa_payload(wa_message(phone="5491100000001")))
    env.work()
    assert len(env.twilio.sent) == 1 and len(env.whatsapp.sent) == 1


def test_delivery_statuses_never_go_back(env):
    post(env, inbound())
    env.work()
    sid = "wamid.out1"  # what the fake channel returned for the reply
    for status in ["read", "delivered", "sent", "undelivered"]:
        params = {"MessageSid": sid, "MessageStatus": status, "AccountSid": "AC_test"}
        assert post(env, params, url=URL + "/status", path="/webhooks/twilio/status").status_code == 204
    assert env.messages("assistant")[0].status == "read"


def test_failed_delivery_is_recorded_with_the_error(env):
    post(env, inbound())
    env.work()
    params = {"MessageSid": "wamid.out1", "MessageStatus": "failed", "ErrorCode": "63016"}
    post(env, params, url=URL + "/status", path="/webhooks/twilio/status")
    reply = env.messages("assistant")[0]
    assert (reply.status, reply.error) == ("failed", "Twilio error 63016")


def test_status_callback_needs_its_own_signed_url(env):
    params = {"MessageSid": "x", "MessageStatus": "delivered"}
    assert post(env, params, url=URL, path="/webhooks/twilio/status").status_code == 403


def test_parse_uses_the_whatsapp_id_and_profile_name():
    message = parse_inbound(inbound(), SANDBOX)
    assert (message.phone, message.display_name, message.kind, message.external_id) == ("5491122223333", "Ana", "text", "SM1")
    without_wa_id = {k: v for k, v in inbound().items() if k != "WaId"}
    assert parse_inbound(without_wa_id, SANDBOX).phone == "5491122223333"


# --- Sending ------------------------------------------------------------------------------------------


class FakeMessages:
    def __init__(self, error=None):
        self.error, self.created = error, []

    def create(self, **kwargs):
        if self.error:
            raise self.error
        self.created.append(kwargs)
        return type("Message", (), {"sid": "SMout"})()


def channel(error=None):
    messages = FakeMessages(error)
    client = type("Client", (), {"messages": messages})()
    return TwilioChannel("AC", "token", SANDBOX, URL + "/status", client=client), messages


def test_sends_to_the_whatsapp_address_with_a_status_callback():
    sender, messages = channel()
    assert sender.send_text(Recipient(None, "5491122223333"), "Hi" * 1000) == "SMout"
    [sent] = messages.created
    assert sent["from_"] == SANDBOX and sent["to"] == "whatsapp:+5491122223333"
    assert len(sent["body"]) == 1600 and sent["status_callback"] == URL + "/status"


@pytest.mark.parametrize(
    "status, code, expected",
    [
        (429, 20429, TemporarySendError),
        (400, 63018, TemporarySendError),  # channel rate limit
        (503, 30001, TemporarySendError),
        (401, 20003, PermanentSendError),  # wrong credentials
        (400, 63015, PermanentSendError),  # recipient has not joined the Sandbox
        (400, 63016, PermanentSendError),  # outside the 24-hour window
        (400, 63038, PermanentSendError),  # daily limit of the account
        (400, 21211, PermanentSendError),  # invalid number
    ],
)
def test_classifies_twilio_errors(status, code, expected):
    sender, _ = channel(TwilioRestException(status, "uri", msg="boom", code=code))
    with pytest.raises(expected, match=str(code)):
        sender.send_text(Recipient(None, "5491122223333"), "Hi")


def test_network_errors_are_retried():
    sender, _ = channel(ConnectionError("down"))
    with pytest.raises(TemporarySendError):
        sender.send_text(Recipient(None, "1"), "Hi")


def test_needs_a_phone_number():
    sender, _ = channel()
    with pytest.raises(PermanentSendError):
        sender.send_text(Recipient("AR.1", None), "Hi")


def test_panel_shows_twilio_conversations_and_appointments_as_whatsapp(env):
    from datetime import timedelta

    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from app.db.models import Conversation, utcnow
    from app.services import appointments, schedule

    post(env, inbound())
    env.work()
    now = utcnow()
    with env.database.write() as session:
        conversation = session.scalar(select(Conversation).where(Conversation.channel == "twilio"))
        day = now.astimezone(schedule.timezone()).date() + timedelta(days=1)
        while not (found := appointments.openings(session, "live", "checkup", day, now)):
            day += timedelta(days=1)
        start = found[0].start.astimezone(schedule.timezone())
        appointments.book(session, "live", conversation.id, "checkup", start.date(), start.time(), "Ana Pérez", now)

    admin = TestClient(env.app)
    admin.post("/api/auth/login", json={"password": "correct horse battery staple"})
    listed = admin.get("/api/panel/conversations").json()
    assert [c["channel"] for c in listed] == ["twilio"] and listed[0]["name"] == "Ana"
    real = [a for a in admin.get("/api/panel/appointments").json() if a["source"] != "fictional"]
    assert [(a["source"], a["patient_name"]) for a in real] == [("whatsapp", "Ana Pérez")]
    visitor = TestClient(env.app)
    assert visitor.get("/api/panel/conversations").json() == []  # not for the public demo view


def test_webhook_url_without_the_path_keeps_twilio_off_with_a_clear_error(monkeypatch, caplog):
    """Seen in a real test: the .env had only the tunnel's address, and every message got a silent 403."""
    from app.config import get_settings
    from app.main import build_channels

    monkeypatch.setattr(get_settings(), "twilio_webhook_url", "https://example.trycloudflare.com")
    assert "twilio" not in build_channels()
    assert any("must be the full URL set in Twilio, ending in /webhooks/twilio" in r.message for r in caplog.records)

    monkeypatch.setattr(get_settings(), "twilio_webhook_url", "https://example.trycloudflare.com/webhooks/twilio/")
    assert "twilio" in build_channels()


def test_rejected_signature_is_explained_in_the_log(env, caplog):
    post(env, inbound(), url="https://example.trycloudflare.com")  # signed with another URL
    assert any("check that TWILIO_WEBHOOK_URL" in r.message for r in caplog.records)
