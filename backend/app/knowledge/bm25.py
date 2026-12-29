"""
Keyword search (BM25), combined with the semantic one.

Embeddings find text with a similar meaning but miss exact references, prices and proper names.
BM25 scores by shared words, giving more weight to the rare ones.
"""

import math
import re
import unicodedata
from collections import Counter

# Standard BM25 parameters: term frequency saturation (k1) and length normalization (b).
K1 = 1.5
B = 0.75

# Too frequent to help the search (without accents, as they are after normalizing).
STOPWORDS = frozenset(
    """
    a al algo ante antes aqui asi aun como con contra cual cuales cuando cuanto cuanta cuantos cuantas de del desde
    donde e el ella ellas ellos en entre era eran es esa esas ese eso esos esta estan estas este esto estos ha han
    hasta hay la las le les lo los mas me mi mis muy ni no nos o otra otras otro otros para pero por porque que quien
    quienes se ser si sin sobre son su sus tambien tiene tienen todo todos tu tus un una unas uno unos y ya yo
    the of and or to in on at by for with from as is are was were be been it its this that these those which what who
    whom how when where why do does did an not no can will would should may might i you we my your our me us if
    """.split()
)

# Numbers with separators ("1,150") as a single token; otherwise, words.
_TOKEN_RE = re.compile(r"\d+(?:[.,]\d+)*|[a-z0-9]+")


def words(text: str) -> list[str]:
    """Lowercase words without accents."""
    text = unicodedata.normalize("NFKD", text.lower())
    return _TOKEN_RE.findall("".join(c for c in text if not unicodedata.combining(c)))


def tokenize(text: str) -> list[str]:
    return [t for t in words(text) if t not in STOPWORDS]


class Bm25:
    def __init__(self, texts: list[str]) -> None:
        self._term_freqs = [Counter(tokenize(t)) for t in texts]
        self._lengths = [sum(tf.values()) for tf in self._term_freqs]
        self._avg_length = sum(self._lengths) / len(texts) if texts else 0
        doc_freq = Counter(term for tf in self._term_freqs for term in tf)
        n = len(texts)
        # The BM25 IDF variant that is never negative (Lucene's).
        self._idf = {term: math.log(1 + (n - df + 0.5) / (df + 0.5)) for term, df in doc_freq.items()}

    def search(self, query: str, k: int) -> list[int]:
        """Positions of the k best texts, best first. Texts with no words in common are left out."""
        terms = [t for t in set(tokenize(query)) if t in self._idf]
        scored = []
        for i, tf in enumerate(self._term_freqs):
            norm = K1 * (1 - B + B * self._lengths[i] / self._avg_length)
            score = sum(self._idf[t] * tf[t] * (K1 + 1) / (tf[t] + norm) for t in terms if tf[t])
            if score > 0:
                scored.append((score, i))
        scored.sort(key=lambda s: (-s[0], s[1]))
        return [i for _, i in scored[:k]]
