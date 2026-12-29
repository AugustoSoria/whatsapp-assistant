"""Daily cap on what the model can spend, kept in the database so a restart does not reset it."""

from datetime import datetime, timezone

from app.assistant.llm import LLM, BudgetExceeded, LLMReply
from app.db.models import LlmUsage
from app.db.session import Database


class BudgetedLLM:
    def __init__(self, llm: LLM, database: Database, daily_tokens: int) -> None:
        self._llm = llm
        self._db = database
        self._daily_tokens = daily_tokens

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMReply:
        if self._daily_tokens > 0 and self.used_today() >= self._daily_tokens:
            raise BudgetExceeded("The daily token limit was reached")
        reply = self._llm.chat(messages, tools)
        self._record(reply.tokens)
        return reply

    def used_today(self) -> int:
        with self._db.read() as session:
            row = session.get(LlmUsage, _today())
            return row.tokens if row else 0

    def _record(self, tokens: int) -> None:
        with self._db.write() as session:
            row = session.get(LlmUsage, _today())
            if row is None:
                row = LlmUsage(day=_today(), tokens=0, calls=0)
                session.add(row)
            row.tokens += tokens
            row.calls += 1


def _today():
    return datetime.now(timezone.utc).date()
