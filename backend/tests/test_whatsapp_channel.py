import json

import httpx
import pytest

from app.channels.base import PermanentSendError, Recipient, TemporarySendError
from app.channels.whatsapp import WhatsAppChannel


def channel(status=200, body=None, requests=None):
    def handler(request):
        if requests is not None:
            requests.append(request)
        return httpx.Response(status, json=body or {"messages": [{"id": "wamid.out"}]})

    return WhatsAppChannel("PHONE_ID", "token", "v27.0", transport=httpx.MockTransport(handler))


def test_sends_to_a_phone_number():
    requests = []
    assert channel(requests=requests).send_text(Recipient("AR.1", "549111"), "Hi") == "wamid.out"
    [request] = requests
    body = json.loads(request.content)
    assert str(request.url) == "https://graph.facebook.com/v27.0/PHONE_ID/messages"
    assert request.headers["Authorization"] == "Bearer token"
    assert body["to"] == "549111" and "recipient" not in body and body["text"]["body"] == "Hi"


def test_sends_to_a_user_id_when_there_is_no_phone_number():
    requests = []
    channel(requests=requests).send_text(Recipient("AR.1", None), "Hi")
    body = json.loads(requests[0].content)
    assert body["recipient"] == "AR.1" and "to" not in body


@pytest.mark.parametrize(
    "status, code, expected",
    [
        (400, 130429, TemporarySendError),  # throughput
        (400, 131056, TemporarySendError),  # too many messages to the same user
        (503, 131016, TemporarySendError),
        (500, 1, TemporarySendError),
        (401, 190, PermanentSendError),  # expired token
        (400, 190, PermanentSendError),  # Graph often uses 400 for token errors
        (400, 0, PermanentSendError),
        (400, 131030, PermanentSendError),  # recipient not in the test number's list
        (400, 131047, PermanentSendError),  # more than 24 hours
    ],
)
def test_classifies_errors(status, code, expected):
    body = {"error": {"message": "boom", "code": code}}
    with pytest.raises(expected):
        channel(status, body).send_text(Recipient(None, "549111"), "Hi")


def test_expired_token_is_reported_loudly(caplog):
    with pytest.raises(PermanentSendError):
        channel(400, {"error": {"message": "Session has expired", "code": 190}}).send_text(Recipient(None, "1"), "Hi")
    assert any(r.levelname == "CRITICAL" and "WHATSAPP_ACCESS_TOKEN" in r.message for r in caplog.records)


def test_typing_indicator_never_raises():
    channel(500, {"error": {"message": "boom", "code": 1}}).show_typing("wamid.1")
