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

    # WhatsApp Cloud API
    whatsapp_phone_number_id: str = ""
    whatsapp_access_token: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_verify_token: str = ""
    whatsapp_api_version: str = "v27.0"

    # Message processing
    max_message_chars: int = 1000
    worker_concurrency: int = 4
    max_attempts: int = 4
    # WhatsApp only allows free-form replies within 24 hours of the user's last message.
    max_message_age_hours: int = 23

    # Web simulator
    cookie_secure: bool = False

    @property
    def database_url(self) -> str:
        return f"sqlite:///{(self.data_dir / 'app.db').as_posix()}"


@lru_cache
def get_settings() -> Settings:
    return Settings()
