"""Vector와 BM25 결과를 RRF로 합친 검색기."""

from __future__ import annotations

from pathlib import Path

from brag.retrieve.base import rrf
from brag.retrieve.bm25 import BM25Retriever
from brag.retrieve.build_index import load_chunks
from brag.retrieve.vector import VectorRetriever
from brag.retrieve.vector import build_retriever as build_vector_retriever
from brag.schemas import RetrievalHit, Stage


class HybridRetriever:
    def __init__(
        self,
        vector: VectorRetriever,
        bm25: BM25Retriever,
        vector_k: int,
        bm25_k: int,
        rrf_k: int,
    ) -> None:
        self.vector = vector
        self.bm25 = bm25
        self.vector_k = vector_k
        self.bm25_k = bm25_k
        self.rrf_k = rrf_k

    def search_stages(
        self,
        query: str,
        models: list[str],
        top_k: int,
    ) -> dict[Stage, list[RetrievalHit]]:
        vector_hits = self.vector.search(query, models, self.vector_k)
        bm25_hits = self.bm25.search(query, models, self.bm25_k)
        hybrid_hits = rrf(
            [vector_hits, bm25_hits],
            k=self.rrf_k,
            top_k=top_k,
        )
        return {
            Stage.VECTOR: vector_hits,
            Stage.BM25: bm25_hits,
            Stage.HYBRID: hybrid_hits,
        }

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        return self.search_stages(query, models, top_k)[Stage.HYBRID]


def build_retriever(cfg: dict) -> HybridRetriever:
    """C의 파이프라인이 호출할 검색기 생성 함수."""

    retrieval_cfg = cfg["retrieval"]
    chunks = load_chunks(Path(cfg["data"]["chunks"]))

    return HybridRetriever(
        vector=build_vector_retriever(cfg),
        bm25=BM25Retriever(
            chunks, kiwi_multi_dict=bool(retrieval_cfg["bm25"].get("kiwi_multi_dict", True))
        ),
        vector_k=int(retrieval_cfg["vector"]["top_k"]),
        bm25_k=int(retrieval_cfg["bm25"]["top_k"]),
        rrf_k=int(retrieval_cfg["hybrid"]["rrf_k"]),
    )
