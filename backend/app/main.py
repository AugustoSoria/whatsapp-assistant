import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.api import chat, webhook
from app.assistant.engine import Assistant
from app.assistant.llm import GroqLLM
from app.channels.base import Channel
from app.channels.web import WebChannel
from app.channels.whatsapp import WhatsAppChannel
from app.config import get_settings
from app.db.session import open_database
from app.knowledge.chunker import load_directory
from app.knowledge.embeddings import E5Embedder
from app.knowledge.search import KnowledgeBase
from app.services.worker import Worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
for noisy in ("httpx", "httpx2", "huggingface_hub"):
    logging.getLogger(noisy).setLevel(logging.ERROR)
logger = logging.getLogger(__name__)


def build_knowledge() -> KnowledgeBase:
    settings = get_settings()
    chunks = load_directory(settings.knowledge_dir)
    knowledge = KnowledgeBase(chunks, E5Embedder(), settings.search_candidates, settings.rrf_k)
    logger.info("Knowledge base ready: %d sections", len(chunks))
    return knowledge


def build_channels() -> dict[str, Channel]:
    settings = get_settings()
    channels: dict[str, Channel] = {"web": WebChannel()}
    required = {
        "WHATSAPP_PHONE_NUMBER_ID": settings.whatsapp_phone_number_id,
        "WHATSAPP_ACCESS_TOKEN": settings.whatsapp_access_token,
        "WHATSAPP_APP_SECRET": settings.whatsapp_app_secret,
        "WHATSAPP_VERIFY_TOKEN": settings.whatsapp_verify_token,
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        logger.warning("WhatsApp is off. Missing in .env: %s", ", ".join(missing))
    else:
        channels["whatsapp"] = WhatsAppChannel(
            settings.whatsapp_phone_number_id, settings.whatsapp_access_token, settings.whatsapp_api_version
        )
    return channels


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not get_settings().groq_api_key:
        logger.warning("GROQ_API_KEY is missing in .env: the assistant cannot answer questions")
    app.state.database = open_database()
    app.state.worker = Worker(app.state.database, Assistant(build_knowledge(), GroqLLM()), build_channels())
    task = asyncio.create_task(app.state.worker.run())
    yield
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task
    await app.state.worker.stop()


app = FastAPI(title="Quillwater Dental assistant (demo)", version="0.1.0", lifespan=lifespan)
app.include_router(webhook.router)
app.include_router(chat.router)


@app.get("/api/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def simulator() -> FileResponse:
    """Minimal simulator. The React one replaces it in stage 3."""
    return FileResponse(Path(__file__).parent / "static" / "index.html")
