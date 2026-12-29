from datetime import datetime, timezone

import pytest

from app.assistant.engine import Assistant, Incoming, Turn, to_chat_format
from app.assistant.llm import LLMError
from app.config import get_settings
from app.knowledge.bm25 import Bm25
from app.knowledge.chunker import chunk_markdown, load_directory
from app.knowledge.language import detect
from app.knowledge.search import KnowledgeBase, reciprocal_rank_fusion
from tests.conftest import FakeEmbedder, FakeLLM


@pytest.fixture
def llm():
    return FakeLLM()


@pytest.fixture
def assistant(llm):
    return Assistant(KnowledgeBase(load_directory(get_settings().knowledge_dir), FakeEmbedder()), llm)


def test_prompt_has_the_relevant_section_and_the_clinic_time(assistant, llm):
    now = datetime(2026, 7, 1, 2, 30, tzinfo=timezone.utc)  # still June 30 in Austin
    result = assistant.respond([], [Incoming("How much is the in-office whitening?")], None, now)
    system = llm.calls[0][0]["content"]
    assert "In-office whitening | $350" in system
    assert "Tuesday, June 30, 2026, 09:30 PM" in system
    assert system.endswith("Write your reply in English.")
    assert "services-and-prices.md#Teeth whitening" in result.sources


def test_follow_up_is_searched_with_the_previous_question(assistant, llm):
    sedation = "nitrous oxide (laughing gas) for $75"
    assistant.respond([], [Incoming("How much does it cost?")], "en")
    assert sedation not in llm.calls[0][0]["content"]  # control: alone, the question does not find it

    history = [Turn("user", "Do you offer laughing gas for nervous patients?"), Turn("assistant", "Yes.")]
    assistant.respond(history, [Incoming("How much does it cost?")], "en")
    assert sedation in llm.calls[1][0]["content"]
    assert [m["role"] for m in llm.calls[1]] == ["system", "user", "assistant", "user"]


def test_short_message_keeps_the_language_of_the_conversation(assistant, llm):
    result = assistant.respond([], [Incoming("ok")], "es")
    assert result.language == "es" and llm.calls[0][0]["content"].endswith("Write your reply in Spanish.")


def test_model_failure_gives_the_contact_details(assistant, llm):
    llm.error = LLMError("down")
    result = assistant.respond([], [Incoming("How much is a dental cleaning?")], None)
    [reply] = result.replies
    assert "(512) 555-0142" in reply.text and reply.kind == "notice"


def test_text_and_audio_together_get_both_replies(assistant):
    result = assistant.respond([], [Incoming("What are your opening hours?"), Incoming("[audio]", False)], None)
    assert [r.kind for r in result.replies] == ["text", "notice"]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Hola", "es"),
        ("hi!", "en"),
        ("¿Atienden los sábados?", "es"),
        ("Do you take Delta Dental?", "en"),
        ("cuanto sale un blanqueamiento", "es"),
        ("me duele mucho una muela, que puedo tomar?", "es"),
        ("ok", None),
        ("123", None),
    ],
)
def test_language_detection(text, expected):
    assert detect(text) == expected


def test_chat_format_removes_markdown():
    assert to_chat_format("## Prices\n* **Cleaning**: $110\n• Exam: $95") == "Prices\n- *Cleaning*: $110\n- Exam: $95"


def test_chunks_keep_their_headings_and_whole_tables():
    chunks = chunk_markdown("a.md", "# Prices\n\n## Cleaning\n\n| A | B |\n|---|---|\n| x | $1 |\n\n## Other\n\ntext")
    assert [c.heading for c in chunks] == ["Cleaning", "Other"]
    assert chunks[0].content.startswith("Prices > Cleaning\n") and "| x | $1 |" in chunks[0].text


def test_bm25_and_fusion():
    index = Bm25(["parking is free", "whitening costs 350", "hours and holidays"])
    assert index.search("free parking?", 3) == [0]
    assert index.search("nothing matches here zzz", 3) == []
    assert reciprocal_rank_fusion([[1, 2, 3], [2, 1], [2]], 60)[0] == 2


def test_hours_and_contact_always_reach_the_model(assistant, llm):
    assistant.respond([], [Incoming("I want to talk to a person")], "en")
    system = llm.calls[0][0]["content"]
    assert "Monday to Thursday | 8:00 AM to 6:00 PM" in system and "Phone: (512) 555-0142" in system
    assert system.count("Monday to Thursday | 8:00 AM") == 1  # not twice when the search also finds it


def test_language_model_loads_once_even_with_simultaneous_first_calls(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.knowledge import language

    loads = []
    original = language.LanguageIdentifier.from_model_file

    def counting(*args, **kwargs):
        loads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(language, "_identifier_instance", None)
    monkeypatch.setattr(language.LanguageIdentifier, "from_model_file", counting)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(language.detect, ["Do you take Delta Dental insurance?"] * 8))
    assert results == ["en"] * 8 and len(loads) == 1


def test_evaluation_wrapper_speaks_the_model_interface():
    """The evaluation scripts are not run by the tests, so at least their model wrapper is checked here."""
    from app.assistant.llm import LLMError
    from eval.run import RecordingLLM

    recorder = RecordingLLM(FakeLLM())
    assert recorder.chat([{"role": "user", "content": "hi"}], None).content == "A standard cleaning costs $110."
    recorder.llm.error = LLMError("down")
    with pytest.raises(LLMError):
        recorder.chat([], None)
    assert recorder.error == "down"
