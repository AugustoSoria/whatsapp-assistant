import asyncio
import logging
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import auth, chat, panel, twilio_webhook, webhook
from app.assistant.engine import Assistant
from app.assistant.llm import GroqLLM
from app.channels.base import Channel
from app.channels.twilio import TwilioChannel
from app.channels.web import WebChannel
from app.channels.whatsapp import WhatsAppChannel
from app.config import BACKEND_DIR, get_settings
from app.db.session import open_database
from app.knowledge.chunker import load_directory
from app.knowledge.embeddings import E5Embedder
from app.knowledge.search import KnowledgeBase
from app.services import cleanup, demo_data
from app.services.usage import BudgetedLLM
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

    twilio_settings = {
        "TWILIO_ACCOUNT_SID": settings.twilio_account_sid,
        "TWILIO_AUTH_TOKEN": settings.twilio_auth_token,
        "TWILIO_WHATSAPP_FROM": settings.twilio_whatsapp_from,
        "TWILIO_WEBHOOK_URL": settings.twilio_webhook_url,
    }
    missing = [name for name, value in twilio_settings.items() if not value]
    if missing:
        logger.warning("Twilio is off. Missing in .env: %s", ", ".join(missing))
    elif not settings.twilio_webhook_url.rstrip("/").endswith(twilio_webhook.router.prefix):
        # Twilio signs the full URL it calls: with any other value every message is rejected with 403.
        logger.error(
            "Twilio is off: TWILIO_WEBHOOK_URL must be the full URL set in Twilio, ending in %s (it is %s)",
            twilio_webhook.router.prefix, settings.twilio_webhook_url,
        )
    else:
        channels["twilio"] = TwilioChannel(
            settings.twilio_account_sid, settings.twilio_auth_token, settings.twilio_whatsapp_from,
            twilio_webhook.status_callback_url(),
        )
    return channels


async def maintenance_loop(database) -> None:
    """Deletes old demo sessions and refreshes the fictional data, every few minutes."""
    while True:
        try:
            await asyncio.to_thread(cleanup.run, database)
            await asyncio.to_thread(demo_data.seed, database)
        except Exception:
            logger.exception("Maintenance failed; it runs again later")
        await asyncio.sleep(get_settings().cleanup_interval_minutes * 60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if not settings.groq_api_key:
        logger.warning("GROQ_API_KEY is missing in .env: the assistant cannot answer questions")
    if not settings.admin_password_hash:
        logger.warning("ADMIN_PASSWORD_HASH is missing in .env: the panel only shows demo data")
    database = open_database()
    app.state.database = database
    llm = BudgetedLLM(GroqLLM(), database, settings.daily_token_limit)
    app.state.worker = Worker(database, Assistant(build_knowledge(), llm), build_channels())
    tasks = [asyncio.create_task(app.state.worker.run()), asyncio.create_task(maintenance_loop(database))]
    yield
    for task in tasks:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    await app.state.worker.stop()


app = FastAPI(title="Quillwater Dental assistant (demo)", version="0.3.0", lifespan=lifespan)
app.include_router(webhook.router)
app.include_router(twilio_webhook.router)
app.include_router(chat.router)
app.include_router(panel.router)
app.include_router(auth.router)


@app.get("/api/health", tags=["health"])
def health() -> dict[str, str]:
    return {"status": "ok"}


FRONTEND_DIR = BACKEND_DIR.parent / "frontend" / "dist"

if (FRONTEND_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIR / "assets"), name="assets")


@app.get("/{path:path}", include_in_schema=False)
def frontend(path: str) -> FileResponse:
    """The React app (simulator and panel). Unknown paths get index.html, so /panel works on reload."""
    if path.startswith(("api/", "webhooks/")):
        raise HTTPException(status_code=404, detail="Not found")
    index = FRONTEND_DIR / "index.html"
    if not index.is_file():
        raise HTTPException(status_code=503, detail="The frontend is not built: run npm run build in frontend/")
    file = (FRONTEND_DIR / path).resolve()
    if path and file.is_file() and file.is_relative_to(FRONTEND_DIR.resolve()):
        return FileResponse(file)  # favicon and other files in public/
    return FileResponse(index)
