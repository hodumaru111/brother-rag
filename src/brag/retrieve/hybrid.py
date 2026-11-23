"""Vector와 BM25 결과를 합친 검색기.

결합 방식은 configs retrieval.hybrid.method 로 고른다.
- rrf: Reciprocal Rank Fusion (순위 기반, 기본값)
- minmax: 검색기별 점수를 0~1 로 정규화해 가중합 (retrieval.hybrid.weights.vector / bm25)
"""

from __future__ import annotations

from pathlib import Path

from brag.retrieve.base import rrf
from brag.retrieve.bm25 import BM25Retriever
from brag.retrieve.build_index import load_chunks
from brag.retrieve.vector import VectorRetriever
from brag.retrieve.vector import build_retriever as build_vector_retriever
from brag.schemas import RetrievalHit, Stage

METHODS = ("rrf", "minmax")


def minmax_fusion(
    rankings: list[list[RetrievalHit]], weights: list[float], top_k: int
) -> list[RetrievalHit]:
    """검색기별 점수를 0~1 로 정규화해 가중합한다. 한쪽 후보에 없으면 그쪽 점수는 0.

    한 검색기의 점수가 모두 같으면(후보가 1건뿐인 경우 포함) 모두 1.0 으로 본다.
    0 으로 두면 그 검색기가 찾은 결과가 아무 기여도 못 해 꼴찌로 밀린다.
    """
    score: dict[str, float] = {}
    first: dict[str, RetrievalHit] = {}
    for hits, weight in zip(rankings, weights, strict=True):
        if not hits:
            continue
        high = max(h.score for h in hits)
        low = min(h.score for h in hits)
        span = high - low
        for h in hits:
            norm = (h.score - low) / span if span else 1.0
            score[h.chunk_id] = score.get(h.chunk_id, 0.0) + weight * norm
            first.setdefault(h.chunk_id, h)
    ordered = sorted(score, key=lambda c: score[c], reverse=True)[:top_k]
    return [
        first[c].model_copy(update={"rank": i, "score": round(score[c], 6)})
        for i, c in enumerate(ordered, 1)
    ]


class HybridRetriever:
    def __init__(
        self,
        vector: VectorRetriever,
        bm25: BM25Retriever,
        vector_k: int,
        bm25_k: int,
        rrf_k: int,
        method: str = "rrf",
        weights: tuple[float, float] = (0.5, 0.5),
    ) -> None:
        if method not in METHODS:
            raise ValueError(f"retrieval.hybrid.method 는 {METHODS} 중 하나여야 합니다: {method!r}")
        self.vector = vector
        self.bm25 = bm25
        self.vector_k = vector_k
        self.bm25_k = bm25_k
        self.rrf_k = rrf_k
        self.method = method
        self.weights = weights

    def fuse(
        self, vector_hits: list[RetrievalHit], bm25_hits: list[RetrievalHit], top_k: int
    ) -> list[RetrievalHit]:
        if self.method == "minmax":
            return minmax_fusion([vector_hits, bm25_hits], list(self.weights), top_k=top_k)
        return rrf([vector_hits, bm25_hits], k=self.rrf_k, top_k=top_k)

    def search_stages(
        self,
        query: str,
        models: list[str],
        top_k: int,
    ) -> dict[Stage, list[RetrievalHit]]:
        vector_hits = self.vector.search(query, models, self.vector_k)
        bm25_hits = self.bm25.search(query, models, self.bm25_k)
        return {
            Stage.VECTOR: vector_hits,
            Stage.BM25: bm25_hits,
            Stage.HYBRID: self.fuse(vector_hits, bm25_hits, top_k),
        }

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        return self.search_stages(query, models, top_k)[Stage.HYBRID]


def hybrid_settings(retrieval_cfg: dict) -> dict:
    """HybridRetriever 인자를 설정에서 읽는다. 서비스(build_retriever)와 tune 이 같이 쓴다."""
    hybrid_cfg = retrieval_cfg["hybrid"]
    weights = hybrid_cfg.get("weights") or {}
    return {
        "vector_k": int(retrieval_cfg["vector"]["top_k"]),
        "bm25_k": int(retrieval_cfg["bm25"]["top_k"]),
        "rrf_k": int(hybrid_cfg["rrf_k"]),
        "method": str(hybrid_cfg.get("method", "rrf")),
        "weights": (float(weights.get("vector", 0.5)), float(weights.get("bm25", 0.5))),
    }


def build_retriever(cfg: dict) -> HybridRetriever:
    """C의 파이프라인이 호출할 검색기 생성 함수."""

    retrieval_cfg = cfg["retrieval"]
    chunks = load_chunks(Path(cfg["data"]["chunks"]))

    return HybridRetriever(
        vector=build_vector_retriever(cfg),
        bm25=BM25Retriever(
            chunks, kiwi_multi_dict=bool(retrieval_cfg["bm25"].get("kiwi_multi_dict", True))
        ),
        **hybrid_settings(retrieval_cfg),
    )
