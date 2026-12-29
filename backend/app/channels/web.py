from app.channels.base import Recipient


class WebChannel:
    """The browser reads new messages from the API, so there is nothing to push."""

    name = "web"

    def send_text(self, recipient: Recipient, text: str) -> str | None:
        return None

    def show_typing(self, external_id: str) -> None:
        pass
