from dataclasses import dataclass, field
from typing import Protocol

from groq import Groq

from app.config import get_settings


class LLMError(Exception):
    pass


class BudgetExceeded(LLMError):
    """The daily spending cap was reached (see services/usage.py)."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: str  # JSON, exactly as the model wrote it


@dataclass(frozen=True)
class LLMReply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens: int = 0  # input + output, for cost tracking


class LLM(Protocol):
    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMReply: ...


class GroqLLM:
    def __init__(self) -> None:
        settings = get_settings()
        self._settings = settings
        # The SDK already retries timeouts, 429 and 5xx, waiting what Groq asks for.
        self._client = (
            Groq(api_key=settings.groq_api_key, timeout=settings.llm_timeout_seconds, max_retries=3)
            if settings.groq_api_key
            else None
        )

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMReply:
        if self._client is None:
            raise LLMError("GROQ_API_KEY is missing in .env")
        try:
            response = self._client.chat.completions.create(
                model=self._settings.groq_model,
                messages=messages,
                temperature=self._settings.llm_temperature,
                reasoning_effort=self._settings.llm_reasoning_effort,
                include_reasoning=False,
                max_completion_tokens=1500,
                **({"tools": tools, "tool_choice": "auto"} if tools else {}),
            )
        except Exception as exc:
            raise LLMError(f"{type(exc).__name__}: {exc}") from exc
        message = response.choices[0].message
        calls = [ToolCall(c.id, c.function.name, c.function.arguments or "{}") for c in message.tool_calls or []]
        text = (message.content or "").strip()
        if not text and not calls:
            raise LLMError("The model returned an empty answer")
        return LLMReply(text, calls, response.usage.total_tokens if response.usage else 0)
