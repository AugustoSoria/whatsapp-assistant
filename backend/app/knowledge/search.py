from typing import Protocol

import numpy as np

from app.knowledge.bm25 import Bm25
from app.knowledge.chunker import Chunk


class Embedder(Protocol):
    def embed_passages(self, texts: list[str]) -> np.ndarray: ...
    def embed_query(self, text: str) -> np.ndarray: ...


def reciprocal_rank_fusion(rankings: list[list[int]], k: int) -> list[int]:
    """
    Merges rankings: each item adds 1 / (k + position) for every ranking it appears in. It only uses
    positions because the scores (cosine and BM25) are on different scales.
    """
    scores: dict[int, float] = {}
    for ranking in rankings:
        for position, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1 / (k + position)
    return sorted(scores, key=lambda item: scores[item], reverse=True)


class KnowledgeBase:
    """Hybrid search over the business documents, held in memory: a few dozen sections need no vector database."""

    def __init__(self, chunks: list[Chunk], embedder: Embedder, candidates: int = 20, rrf_k: int = 60) -> None:
        self.chunks = chunks
        self._embedder = embedder
        self._candidates = candidates
        self._rrf_k = rrf_k
        contents = [c.content for c in chunks]
        self._vectors = embedder.embed_passages(contents)
        self._bm25 = Bm25(contents)

    def sections(self, headings: list[str]) -> list[Chunk]:
        found = [c for c in self.chunks if c.heading in headings]
        if len(found) != len(headings):
            raise ValueError(f"Sections not found in the knowledge base: {headings}")
        return found

    def search(self, queries: list[str], top_k: int) -> list[Chunk]:
        """Runs both searches for every query and merges all the rankings."""
        rankings: list[list[int]] = []
        for query in queries:
            similarity = self._vectors @ self._embedder.embed_query(query)
            rankings.append(np.argsort(-similarity)[: self._candidates].tolist())
            rankings.append(self._bm25.search(query, self._candidates))
        return [self.chunks[i] for i in reciprocal_rank_fusion(rankings, self._rrf_k)[:top_k]]
