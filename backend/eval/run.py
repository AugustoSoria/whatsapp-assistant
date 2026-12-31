"""
Evaluates the assistant with the real search and the real model.

    python -m eval.run --search     only the search: no API key, takes seconds
    python -m eval.run              search and answers (one model call per question)
    python -m eval.run --only open-now --only booking

The checks are regular expressions: they catch a wrong price or an invented fact, not a clumsy tone.
Read the answers too: they are printed and saved in eval/results/.
"""

import argparse
import json
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import tempfile

from app.assistant.engine import Assistant, Incoming, Turn
from app.assistant.tools import Toolbox
from app.db.session import Database
from app.assistant.llm import GroqLLM, LLMError
from app.config import get_settings
from app.db.models import Conversation
from app.knowledge.language import detect
from app.main import build_knowledge
from app.services.schedule import SERVICES

HERE = Path(__file__).parent
NOW = datetime(2026, 12, 20, 20, 0, tzinfo=timezone.utc)  # Sunday, 2 PM in Austin


class RecordingLLM:
    def __init__(self, llm) -> None:
        self.llm, self.error = llm, None

    def chat(self, messages, tools=None):
        self.error = None
        try:
            return self.llm.chat(messages, tools)
        except LLMError as exc:
            self.error = str(exc)
            raise


def check(case: dict, answer: str) -> list[str]:
    problems = [f"missing /{p}/" for p in case["must"] if not re.search(p, answer, re.I)]
    problems += [f"forbidden /{p}/" for p in case.get("must_not", []) if re.search(p, answer, re.I)]
    # Internal service keys are for the tools only, in every answer.
    problems += [f"internal key {k}" for k in SERVICES if re.search(rf"\b{k}\b", answer)]
    expected = case.get("language", "en")
    if (found := detect(answer)) not in (None, expected):
        problems.append(f"answered in {found}, expected {expected}")
    return problems


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--search", action="store_true", help="only the search, without the model")
    parser.add_argument("--only", action="append", help="question ID (can be repeated)")
    args = parser.parse_args()

    settings = get_settings()
    if not args.search and not settings.groq_api_key:
        print("GROQ_API_KEY is missing in .env. Use --search to evaluate only the search.")
        return 2
    cases = json.loads((HERE / "questions.json").read_text("utf-8"))
    cases = [c for c in cases if not args.only or c["id"] in args.only]
    knowledge = build_knowledge()
    failed = 0

    print(f"\n== Search: is the right section in the {settings.top_k} sent to the model?")
    for case in cases:
        if "section" not in case:
            continue
        previous = next((text for role, text in reversed(case.get("history", [])) if role == "user"), None)
        queries = [case["question"]] + ([f"{previous}\n{case['question']}"] if previous else [])
        headings = [c.heading for c in knowledge.search(queries, settings.top_k)]
        position = headings.index(case["section"]) + 1 if case["section"] in headings else None
        failed += position is None
        print(f"  {'ok  ' if position else 'FAIL'} {case['id']:22} position {position}")
    if args.search:
        return int(failed > 0)

    llm = RecordingLLM(GroqLLM())
    assistant = Assistant(knowledge, llm)
    results = []
    print(f"\n== Answers with {settings.groq_model}")
    for case in cases:
        started = time.monotonic()
        history = [Turn(role, text) for role, text in case.get("history", [])]
        # The same tools as in production, on an empty calendar of its own.
        database = Database(f"sqlite:///{Path(tempfile.mkdtemp(), 'eval.db').as_posix()}")
        database.create_tables()
        with database.write() as session:
            session.add(Conversation(channel="web", user_key=case["id"]))
        toolbox = Toolbox(database, 1, "web:1", 10**9, None, NOW)
        result = assistant.respond(history, [Incoming(case["question"])], None, NOW, toolbox)
        database.engine.dispose()
        answer = result.replies[0].text
        problems = [f"model error: {llm.error}"] if llm.error else check(case, answer)
        failed += bool(problems)
        seconds = round(time.monotonic() - started, 1)
        results.append({"id": case["id"], "question": case["question"], "answer": answer, "problems": problems,
                        "seconds": seconds, "sources": result.sources, "tools": result.tool_calls})
        print(f"\n{'FAIL' if problems else 'ok  '} {case['id']} ({seconds} s) {'; '.join(problems)}")
        print(f"  Q: {case['question']}\n  A: " + answer.replace("\n", "\n     "))
        for name, arguments, outcome in result.tool_calls:
            print(f"     [{name}({arguments}) -> {outcome[:90]}]")

    folder = HERE / "results"
    folder.mkdir(exist_ok=True)
    path = folder / f"{settings.groq_model.split('/')[-1]}-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2), "utf-8")
    passed = sum(not r["problems"] for r in results)
    print(f"\n{passed}/{len(results)} answers passed. Saved in {path}")
    return int(failed > 0)


if __name__ == "__main__":
    raise SystemExit(main())
