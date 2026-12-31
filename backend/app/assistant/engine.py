"""
The assistant's logic. It knows nothing about WhatsApp, the web, or the database: it takes a conversation
and returns what to reply, so every channel shares the same behavior.
"""

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal
from zoneinfo import ZoneInfo

from app.assistant import prompts
from app.assistant.llm import LLM, BudgetExceeded, LLMError
from app.assistant.tools import Toolbox
from app.config import get_settings
from app.knowledge import language as language_detector
from app.knowledge.search import KnowledgeBase
from app.services.schedule import SERVICES

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Turn:
    role: Literal["user", "assistant"]
    text: str


@dataclass(frozen=True)
class Incoming:
    text: str
    readable: bool = True  # False for audio, images, and anything else that is not text


@dataclass(frozen=True)
class Reply:
    text: str
    # "notice" marks canned messages, which are kept out of the history the model sees.
    kind: Literal["text", "notice"] = "text"


@dataclass(frozen=True)
class Result:
    replies: list[Reply]
    language: str | None
    sources: list[str] = field(default_factory=list)
    tool_calls: list[tuple[str, str, str]] = field(default_factory=list)  # (name, arguments, result)


# Each round is a model call: enough for "check, propose" or "list, propose cancellation, ..." in one turn.
MAX_TOOL_ROUNDS = 5

# The key is what the tools take; the names are what the patient reads, in each language.
SERVICES_TEXT = "\n".join(
    f"  - {s.key}: {s.name} (in Spanish: {s.name_es}), {s.minutes} minutes, {s.price}" for s in SERVICES.values()
)


# Typographic hyphens and spaces that some models use inside phone numbers and prices.
_SPECIAL_CHARS = str.maketrans({"\u2011": "-", "\u2010": "-", "\u00a0": " ", "\u202f": " ", "\u2009": " "})


def to_chat_format(text: str) -> str:
    """Models slip into Markdown even when told not to. Messaging apps use *single* asterisks for bold."""
    text = text.translate(_SPECIAL_CHARS)
    text = re.sub(r"\*\*(.+?)\*\*", r"*\1*", text)
    text = re.sub(r"^#{1,6}\s+", "", text, flags=re.MULTILINE)
    text = re.sub(r"^([ \t]*)[*•]\s+", r"\1- ", text, flags=re.MULTILINE)
    return text.strip()


class Assistant:
    def __init__(self, knowledge: KnowledgeBase, llm: LLM) -> None:
        self._knowledge = knowledge
        self._llm = llm
        language_detector.warmup()

    def respond(
        self,
        history: list[Turn],
        incoming: list[Incoming],
        language: str | None,
        now: datetime | None = None,
        toolbox: Toolbox | None = None,
    ) -> Result:
        """`language` is the one the conversation had so far ("en", "es") or None if it is not known yet."""
        settings = get_settings()
        texts = [m.text[: settings.max_message_chars] for m in incoming if m.readable and m.text.strip()]
        language = next((found for t in reversed(texts) if (found := language_detector.detect(t))), language)

        replies: list[Reply] = []
        sources: list[str] = []
        calls: list[tuple[str, str, str]] = []
        if texts:
            try:
                answer, sources = self._answer(
                    history, "\n".join(texts), language, now or datetime.now(timezone.utc), toolbox, calls
                )
                replies.append(Reply(answer))
            except LLMError as exc:
                logger.error("The model could not answer: %s", exc)
                contact = {"phone": settings.business_phone, "email": settings.business_email}
                notice = prompts.DAILY_LIMIT if isinstance(exc, BudgetExceeded) else prompts.UNAVAILABLE
                replies.append(Reply(prompts.fixed_text(notice, language, **contact), "notice"))
        if toolbox and toolbox.confirmed:
            # First, and also when the model failed after booking: the patient must know it is done.
            replies[:0] = [Reply(prompts.confirmation_text(e, language, settings.business_phone)) for e in toolbox.confirmed]
        if any(not m.readable for m in incoming):
            replies.append(Reply(prompts.fixed_text(prompts.TEXT_ONLY, language), "notice"))
        return Result(replies, language, sources, calls)

    def _answer(
        self,
        history: list[Turn],
        question: str,
        language: str | None,
        now: datetime,
        toolbox: Toolbox | None,
        calls: list[tuple[str, str, str]],
    ) -> tuple[str, list[str]]:
        settings = get_settings()
        # "And for kids?" means nothing on its own, so the previous question is searched along with it.
        previous = next((t.text for t in reversed(history) if t.role == "user"), None)
        queries = [question] + ([f"{previous[:500]}\n{question}"] if previous else [])
        pinned = self._knowledge.sections(settings.always_included)
        chunks = pinned + [c for c in self._knowledge.search(queries, settings.top_k) if c not in pinned]

        local_now = now.astimezone(ZoneInfo(settings.business_timezone))
        system = prompts.SYSTEM_PROMPT.format(
            name=settings.business_name,
            phone=settings.business_phone,
            email=settings.business_email,
            now=f"{local_now:%A, %B} {local_now.day}, {local_now.year}, {local_now:%I:%M %p}",
            knowledge="\n\n".join(c.content for c in chunks),
            services=SERVICES_TEXT,
            context=toolbox.context() if toolbox else "Booking tools are not available in this chat: give the phone number.",
        )
        reply_language = (
            prompts.LANGUAGE_KNOWN.format(language=language_detector.LANGUAGES[language])
            if language
            else prompts.LANGUAGE_UNKNOWN
        )
        messages: list[dict] = [
            {"role": "system", "content": f"{system}\n\n{reply_language}"},
            *({"role": t.role, "content": t.text} for t in history[-settings.history_max_messages :]),
            {"role": "user", "content": question},
        ]
        definitions = toolbox.definitions() if toolbox else None
        for round_number in range(MAX_TOOL_ROUNDS):
            # The last round goes without tools, so the model has to answer with text.
            last = round_number == MAX_TOOL_ROUNDS - 1
            reply = self._llm.chat(messages, None if last else definitions)
            if not reply.tool_calls:
                if not reply.content:
                    raise LLMError("The model returned an empty answer")
                return to_chat_format(reply.content), [f"{c.source}#{c.heading}" for c in chunks]
            messages.append(
                {
                    "role": "assistant",
                    "content": reply.content,
                    "tool_calls": [
                        {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
                        for c in reply.tool_calls
                    ],
                }
            )
            for call in reply.tool_calls:
                result = toolbox.call(call.name, call.arguments)
                calls.append((call.name, call.arguments, result))
                messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        raise LLMError("The model kept calling tools without answering")
