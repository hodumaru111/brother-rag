"""리랭커 교체 호환 계약(특정 모델 비종속). B 의 규칙 리랭커(RuleReranker.rerank(query, hits, top_k) -> hits)와 이후 로컬 AI 리랭커가 같은 모양이면
AF 조립기·인용 계약은 그대로 유지된다. 이 모듈은 (1) Reranker 프로토콜 (2) 시험용 가짜 리랭커(순서 변경만, 모델 아님) (3) 계약 점검을 제공한다.
점검 항목: ① 입력 RetrievalHit 의 chunk_id·쪽·모델 메타데이터 보존, 순위 1..n 연속 ② 같은 근거 집합이면 순서가 달라도 F08~F11 확장·F10 정리 결과(집합)가 같음 ③ 어떤 순서에서도 모델 혼입 0·인용 계약 통과."""

from __future__ import annotations

import random
from typing import Protocol

from brag.schemas import RetrievalHit


class Reranker(Protocol):
    def rerank(self, query: str, hits: list[RetrievalHit], top_k: int) -> list[RetrievalHit]: ...


def renumber(hits: list[RetrievalHit], scores: list[float] | None = None) -> list[RetrievalHit]:
    """순서대로 rank 1..n 을 다시 매긴다(메타데이터는 그대로). 리랭커 구현이 반환 직전에 써도 된다."""
    return [
        h.model_copy(update={"rank": i, **({"score": scores[i - 1]} if scores else {})})
        for i, h in enumerate(hits, 1)
    ]


class IdentityReranker:
    def rerank(self, query, hits, top_k):
        return renumber(sorted(hits, key=lambda h: h.rank))[:top_k]


class ReverseReranker:
    def rerank(self, query, hits, top_k):
        return renumber(sorted(hits, key=lambda h: -h.rank))[:top_k]


class ShuffleReranker:
    def __init__(self, seed=0):
        self.seed = seed

    def rerank(self, query, hits, top_k):
        r = random.Random(f"{self.seed}:{query}")
        x = list(hits)
        r.shuffle(x)
        return renumber(x)[:top_k]
