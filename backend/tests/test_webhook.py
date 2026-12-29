import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.channels.base import PermanentSendError, TemporarySendError
from app.db.models import Conversation, Message, utcnow
from tests.conftest import wa_message, wa_payload


def verify(env, **changes):
    params = {"hub.mode": "subscribe", "hub.verify_token": "test-verify", "hub.challenge": "12345", **changes}
    return env.client.get("/webhooks/whatsapp", params=params)


def conversations(env):
    with env.database.read() as session:
        return session.scalars(select(Conversation).order_by(Conversation.id)).all()


# --- Verification and signature ---------------------------------------------------


def test_verification_returns_the_challenge(env):
    response = verify(env)
    assert (response.status_code, response.text) == (200, "12345")


@pytest.mark.parametrize("changes", [{"hub.verify_token": "wrong"}, {"hub.verify_token": ""}, {"hub.mode": "other"}])
def test_verification_rejects_a_bad_request(env, changes):
    assert verify(env, **changes).status_code == 403


def test_verification_is_refused_when_no_verify_token_is_configured(env, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "whatsapp_verify_token", "")
    assert verify(env, **{"hub.verify_token": ""}).status_code == 403


def test_signed_message_is_accepted_and_answered_later(env):
    assert env.post_webhook(wa_payload(wa_message())).status_code == 200
    assert env.llm.calls == [] and env.whatsapp.sent == []  # the webhook does not wait for the model
    env.work()
    [(recipient, text)] = env.whatsapp.sent
    assert recipient.phone == "5491100000001" and text == "A standard cleaning costs $110."


@pytest.mark.parametrize("header", [None, "", "sha256=", "sha256=" + "0" * 64, "sha1=abc", "sha256=ñandú".encode()])
def test_missing_or_wrong_signature_is_rejected(env, header):
    headers = {"X-Hub-Signature-256": header} if header is not None else {}
    response = env.client.post("/webhooks/whatsapp", content=json.dumps(wa_payload(wa_message())), headers=headers)
    assert response.status_code == 403
    assert env.messages() == []


def test_signature_made_with_another_secret_is_rejected(env):
    assert env.post_webhook(wa_payload(wa_message()), secret="other").status_code == 403


def test_body_changed_after_signing_is_rejected(env):
    import hashlib
    import hmac

    body = json.dumps(wa_payload(wa_message())).encode()
    signature = "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest()
    tampered = body.replace(b"cleaning", b"whitening")
    response = env.client.post("/webhooks/whatsapp", content=tampered, headers={"X-Hub-Signature-256": signature})
    assert response.status_code == 403


def test_everything_is_rejected_without_an_app_secret(env, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "whatsapp_app_secret", "")
    assert env.post_webhook(wa_payload(wa_message()), secret="").status_code == 403


def test_oversized_body_is_rejected(env):
    assert env.client.post("/webhooks/whatsapp", content=b"x" * (3 * 1024 * 1024 + 1)).status_code == 413


# --- Repeated messages --------------------------------------------------------------


def test_repeated_message_is_answered_once(env):
    payload = wa_payload(wa_message())
    env.post_webhook(payload)
    env.post_webhook(payload)
    env.work()
    env.post_webhook(payload)  # Meta can also repeat it after it was answered
    env.work()
    assert len(env.whatsapp.sent) == 1 and len(env.llm.calls) == 1


def test_simultaneous_copies_are_stored_once(env):
    payload = wa_payload(wa_message())
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: env.post_webhook(payload).status_code, range(16)))
    assert codes == [200] * 16
    assert len(env.messages()) == 1 and len(conversations(env)) == 1


def test_copy_inside_the_same_batch_is_stored_once(env):
    env.post_webhook(wa_payload(wa_message(), wa_message(), wa_message(id="wamid.2", text="And whitening?")))
    assert [m.external_id for m in env.messages()] == ["wamid.1", "wamid.2"]


# --- Content ------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["audio", "image", "document", "sticker", "unsupported"])
def test_non_text_message_gets_a_kind_notice_without_using_the_model(env, kind):
    message = wa_message(type=kind, **{kind: {"id": "media"}})
    del message["text"]
    env.post_webhook(wa_payload(message))
    env.work()
    [(_, text)] = env.whatsapp.sent
    assert "only read text" in text and "solo puedo leer texto" in text  # both: the language is not known yet
    assert env.llm.calls == []


def test_notice_uses_the_language_of_the_conversation(env):
    env.post_webhook(wa_payload(wa_message(text="Hola, ¿cuánto cuesta una limpieza dental?")))
    env.work()
    env.post_webhook(wa_payload(wa_message(id="wamid.2", type="audio", audio={"id": "a"})))
    env.work()
    assert env.whatsapp.sent[-1][1].startswith("¡Gracias") and "only read" not in env.whatsapp.sent[-1][1]


def test_reactions_and_other_numbers_are_ignored(env):
    env.post_webhook(wa_payload(wa_message(type="reaction", reaction={"emoji": "👍"})))
    env.post_webhook(wa_payload(wa_message(id="wamid.2"), phone_number_id="ANOTHER"))
    assert env.messages() == []


def test_malformed_message_does_not_block_the_rest(env):
    response = env.post_webhook(wa_payload({"id": "x"}, wa_message()))
    assert response.status_code == 200
    assert [m.external_id for m in env.messages()] == ["wamid.1"]


def test_message_too_old_to_reply_to_is_not_answered(env):
    env.post_webhook(wa_payload(wa_message(age=25 * 3600)))
    env.work()
    assert env.whatsapp.sent == [] and env.messages()[0].status == "expired"


# --- Who is writing -----------------------------------------------------------------


def test_user_without_a_phone_number_is_answered_by_user_id(env):
    env.post_webhook(wa_payload(wa_message(phone=None, user_id="AR.1")))
    env.work()
    [(recipient, _)] = env.whatsapp.sent
    assert (recipient.phone, recipient.user_key) == (None, "AR.1")


def test_same_person_keeps_one_conversation(env):
    env.post_webhook(wa_payload(wa_message(id="a", phone="549111")))
    env.post_webhook(wa_payload(wa_message(id="b", phone=None, user_id="AR.1")))
    assert len(conversations(env)) == 2  # nothing links them yet
    env.post_webhook(wa_payload(wa_message(id="c", phone="549111", user_id="AR.1")))
    [conversation] = conversations(env)
    assert (conversation.phone, conversation.user_key) == ("549111", "AR.1")
    assert {m.conversation_id for m in env.messages()} == {conversation.id} and len(env.messages()) == 3


def test_reassigned_phone_number_does_not_inherit_the_conversation(env):
    env.post_webhook(wa_payload(wa_message(id="a", phone="549111", user_id="AR.1")))
    env.post_webhook(wa_payload(wa_message(id="b", phone="549111", user_id="AR.2")))
    first, second = conversations(env)
    assert (first.user_key, first.phone) == ("AR.1", None)
    assert (second.user_key, second.phone) == ("AR.2", "549111")


def test_user_id_change_keeps_the_conversation(env):
    env.post_webhook(wa_payload(wa_message(id="a", phone=None, user_id="AR.1")))
    system = {"type": "user_changed_user_id", "previous_user_id": "AR.1", "user_id": "AR.9"}
    env.post_webhook(wa_payload({"id": "s", "timestamp": "1", "type": "system", "system": system}))
    assert [c.user_key for c in conversations(env)] == ["AR.9"]


# --- Delivery -------------------------------------------------------------------------


def make_due(env):
    with env.database.write() as session:
        for message in session.scalars(select(Message).where(Message.status == "pending")):
            message.next_attempt_at = utcnow()


def test_temporary_error_is_retried_without_asking_the_model_again(env):
    env.whatsapp.errors = [TemporarySendError("rate limit")]
    env.post_webhook(wa_payload(wa_message()))
    env.work()
    assert env.whatsapp.sent == [] and env.messages("assistant")[0].status == "pending"
    env.work()
    assert env.whatsapp.sent == []  # waits before trying again
    make_due(env)
    env.work()
    assert len(env.whatsapp.sent) == 1 and len(env.llm.calls) == 1


def test_waiting_reply_keeps_its_turn_when_a_new_message_arrives(env):
    env.whatsapp.errors = [TemporarySendError("rate limit")]
    env.post_webhook(wa_payload(wa_message()))
    env.work()
    env.post_webhook(wa_payload(wa_message(id="wamid.2", text="And whitening?")))
    env.work()  # the conversation is processed again, for the new message
    assert env.whatsapp.sent == []  # neither the waiting reply nor the new one jumps the queue
    make_due(env)
    env.work()
    assert [text for _, text in env.whatsapp.sent] == ["A standard cleaning costs $110."] * 2


def test_gives_up_after_the_last_attempt(env):
    env.whatsapp.errors = [TemporarySendError("down")] * 10
    env.post_webhook(wa_payload(wa_message()))
    for _ in range(6):
        env.work()
        make_due(env)
    [reply] = env.messages("assistant")
    assert (reply.status, reply.attempts) == ("failed", 4)


def test_permanent_error_is_not_retried(env):
    env.whatsapp.errors = [PermanentSendError("token expired")]
    env.post_webhook(wa_payload(wa_message()))
    env.work()
    env.work()
    [reply] = env.messages("assistant")
    assert (reply.status, reply.error) == ("failed", "token expired") and env.whatsapp.sent == []


def test_delivery_status_never_goes_back(env):
    env.post_webhook(wa_payload(wa_message()))
    env.work()
    for status in ["read", "delivered", "sent", "failed"]:
        env.post_webhook(wa_payload(statuses=[{"id": "wamid.out1", "status": status}]))
    assert env.messages("assistant")[0].status == "read"
