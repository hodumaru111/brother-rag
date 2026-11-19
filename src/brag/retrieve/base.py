"""[역할 B] 검색기 인터페이스. 모든 검색기는 이 형태를 따른다."""

from __future__ import annotations

from typing import Protocol

from brag.schemas import RetrievalHit


class Retriever(Protocol):
    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        """models 가 비어 있지 않으면 applicable_models 와 교집합이 있는 청크만 반환."""
        ...


def rrf(rankings: list[list[RetrievalHit]], k: int = 60, top_k: int = 20) -> list[RetrievalHit]:
    """Reciprocal Rank Fusion. chunk_id 기준 중복 제거 후 재순위."""
    score: dict[str, float] = {}
    first: dict[str, RetrievalHit] = {}
    for hits in rankings:
        for h in hits:
            score[h.chunk_id] = score.get(h.chunk_id, 0.0) + 1.0 / (k + h.rank)
            first.setdefault(h.chunk_id, h)
    ordered = sorted(score, key=lambda c: score[c], reverse=True)[:top_k]
    return [
        first[c].model_copy(update={"rank": i, "score": round(score[c], 6)})
        for i, c in enumerate(ordered, 1)
    ]
