"""
Detects whether the user writes in English or Spanish, so the prompt can name the reply language.

Asking the model to "answer in the user's language" is not reliable when the documents are in another one.
Detection is local and takes under a millisecond.
"""

import threading

from py3langid.langid import MODEL_FILE, LanguageIdentifier

from app.knowledge.bm25 import words

LANGUAGES = {"en": "English", "es": "Spanish"}

# Below this, the text is too short or ambiguous and the conversation's previous language is used.
MIN_CONFIDENCE = 0.8

# Very short messages are common in chat, and the statistical model needs more text than this.
_COMMON = {
    "es": "hola buenas buenos dias tardes noches gracias si vale dale bueno precio precios horario horarios turno "
    "cita donde cuando cuanto cuesta quiero chau adios ayuda limpieza dentista",
    "en": "hi hello hey thanks thank you yes yep sure please price prices hours open closed appointment where when "
    "how much want bye help cleaning dentist good morning afternoon evening",
}
_WORDS = {code: frozenset(words.split()) for code, words in _COMMON.items()}


_identifier_instance: LanguageIdentifier | None = None
_lock = threading.Lock()


def _identifier() -> LanguageIdentifier:
    """Loading the model takes about a second: it happens once, even if several replies start at the same time."""
    global _identifier_instance
    with _lock:
        if _identifier_instance is None:
            identifier = LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)
            identifier.set_languages(LANGUAGES)
            _identifier_instance = identifier
    return _identifier_instance


def warmup() -> None:
    """Loads the model at startup, so the first reply does not wait for it."""
    _identifier()


def detect(text: str) -> str | None:
    """Returns "en", "es", or None when there is not enough certainty."""
    tokens = words(text)
    hits = {code: sum(t in vocabulary for t in tokens) for code, vocabulary in _WORDS.items()}
    if hits["en"] != hits["es"] and len(tokens) <= 4:
        return max(hits, key=hits.get)
    if len(tokens) < 3:
        return None
    code, confidence = _identifier().classify(text)
    return code if confidence >= MIN_CONFIDENCE else None
