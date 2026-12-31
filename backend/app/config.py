from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR.parent / ".env", extra="ignore")

    # Business
    business_name: str = "Quillwater Dental"
    business_phone: str = "(512) 555-0142"
    business_email: str = "hello@quillwaterdental.example"
    business_timezone: str = "America/Chicago"

    # Language model (Groq)
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-120b"
    llm_temperature: float = 0.2
    llm_reasoning_effort: Literal["low", "medium", "high"] = "low"
    llm_timeout_seconds: float = 30
    history_max_messages: int = 10

    # Knowledge base
    knowledge_dir: Path = BACKEND_DIR / "knowledge_base"
    embedding_repo: str = "Xenova/multilingual-e5-small"
    # Pinned, so the model cannot change under us.
    embedding_revision: str = "761b726dd34fb83930e26aab4e9ac3899aa1fa78"
    embedding_file: str = "onnx/model_quantized.onnx"
    top_k: int = 6
    # Sections the model always gets, whatever the question: needed to hand over to a person.
    always_included: list[str] = ["Opening hours", "Contact details"]
    search_candidates: int = 20
    rrf_k: int = 60

    # Storage
    data_dir: Path = BACKEND_DIR / "data"
    # Separate from data_dir: in Docker the model is baked into the image and data_dir is a volume.
    models_dir: Path | None = None

    @property
    def embedding_dir(self) -> Path:
        # One folder per revision: a new revision is downloaded, never mixed with the files of the old one.
        return (self.models_dir or self.data_dir / "models") / f"e5-small-{self.embedding_revision[:12]}"

    # WhatsApp Cloud API
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_api_version: str = "v27.0"

    # WhatsApp through Twilio (the Sandbox works too)
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    # The sender, as Twilio writes it. The Sandbox's shared number is whatsapp:+14155238886.
    twilio_whatsapp_from: str = ""
    # The exact public URL set in Twilio for incoming messages, ending in /webhooks/twilio. The signature is
    # checked against it, because behind a tunnel or proxy the server sees a different URL.
    twilio_webhook_url: str = ""

    # Message processing
    max_message_chars: int = 1000
    worker_concurrency: int = 4
    max_attempts: int = 4
    # WhatsApp only allows free-form replies within 24 hours of the user's last message.
    max_message_age_hours: int = 23

    # Web simulator and panel
    cookie_secure: bool = False
    # Behind a proxy or CDN, the header with the visitor's real IP. Empty: the connection's IP.
    client_ip_header: str = ""
    # scrypt hash of the panel password: python -m app.cli hash-password. Empty: no admin login.
    admin_password_hash: str = ""
    admin_session_hours: int = 12

    # Limits for the public demo (0 = no limit)
    chat_messages_per_minute: int = 6
    chat_messages_per_hour_per_ip: int = 40
    chat_messages_per_hour_per_session: int = 25
    panel_actions_per_hour_per_ip: int = 60
    login_attempts_per_15_minutes: int = 5
    # About USD 0.10 a day with gpt-oss-120b at Groq's December 2026 prices.
    daily_token_limit: int = 250_000
    # Web conversations (and their appointments and contacts) are deleted after this long without activity.
    web_session_ttl_hours: int = 24
    cleanup_interval_minutes: int = 10

    @property
    def database_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'app.db').as_posix()}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
