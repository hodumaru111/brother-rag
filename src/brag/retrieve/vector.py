"""저장된 임베딩 색인을 사용한 Vector 검색."""

from __future__ import annotations

import json
from collections.abc import Callable
from math import sqrt
from pathlib import Path

from openai import OpenAI

from brag.retrieve.build_index import load_chunks, sha256_file
from brag.runtime import Deadline, call_with_retry, current_deadline
from brag.schemas import Chunk, RetrievalHit
from brag.settings import require


def cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        raise ValueError("벡터 차원이 다릅니다")

    length = sqrt(sum(x * x for x in a)) * sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / length if length else 0.0


class VectorRetriever:
    def __init__(
        self,
        chunks: list[Chunk],
        vectors: list[list[float]],
        embed_query: Callable[[str], list[float]],
    ) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("청크와 벡터 개수가 다릅니다")

        self.chunks = chunks
        self.vectors = vectors
        self.embed_query = embed_query

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        wanted_models = set(models)
        query_vector = self.embed_query(query)
        scored: list[tuple[float, Chunk]] = []

        for chunk, vector in zip(self.chunks, self.vectors, strict=True):
            if wanted_models and not wanted_models.intersection(chunk.applicable_models):
                continue
            scored.append((cosine(query_vector, vector), chunk))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            RetrievalHit(
                chunk_id=chunk.chunk_id,
                rank=rank,
                score=score,
                document_id=chunk.document_id,
                page_start=chunk.page_start,
                page_end=chunk.page_end,
                applicable_models=chunk.applicable_models,
            )
            for rank, (score, chunk) in enumerate(scored[:top_k], start=1)
        ]


EMBED_CALL_TIMEOUT_S = 15.0  # 질문 임베딩 호출 1회의 상한(요청 남은 시간이 더 짧으면 그 값)


def make_query_embedder(client, model: str, dimension: int) -> Callable[[str], list[float]]:
    """질문 임베딩 함수. 요청 Deadline(brag.runtime.bind_deadline)이 있으면 그 남은 시간 안에서만 호출하고,
    없으면(색인 점검·튜닝 도구) EMBED_CALL_TIMEOUT_S 한도를 쓴다. 연결 오류만 1회 재시도하며 남은 시간이 모자라면 하지 않는다."""

    def embed_query(query: str) -> list[float]:
        deadline = current_deadline()
        if deadline is not None:
            deadline.check("embedding")
        else:
            deadline = Deadline(EMBED_CALL_TIMEOUT_S)

        cap = deadline.embed_call_timeout_s or EMBED_CALL_TIMEOUT_S
        idx = [0]  # 시도 번호(0=첫 시도): 진단 기록에서 재시도를 센다

        def attempt(remaining_s: float):
            n = idx[0]
            idx[0] += 1
            deadline.embed_begin()
            try:
                response = client.embeddings.create(
                    model=model,
                    input=query,
                    encoding_format="float",
                    timeout=max(min(remaining_s, cap), 0.001),
                )
            except BaseException:
                deadline.embed_end(n, ok=False)
                raise
            deadline.embed_end(n, ok=True)
            return response

        response, _ = call_with_retry(
            attempt,
            deadline,
            deadline.max_retries,
            min_retry_remaining_s=deadline.retry_min_remaining_s,
        )
        vector = response.data[0].embedding
        if len(vector) != dimension:
            raise ValueError("질문 벡터와 색인 벡터의 차원이 다릅니다")
        return vector

    return embed_query


def build_retriever(cfg: dict) -> VectorRetriever:
    """설정과 저장된 색인으로 검색기를 만든다. 검색할 때만 API를 호출한다."""

    chunks_path = Path(cfg["data"]["chunks"])
    index_dir = Path(cfg["data"]["index_dir"])
    model = cfg["retrieval"]["vector"]["embedding_model"]

    meta_path = index_dir / "index_meta.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"색인 메타데이터가 없습니다: {meta_path}")

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    chunks = load_chunks(chunks_path)

    if meta["chunks_sha256"] != sha256_file(chunks_path):
        raise ValueError("색인을 만든 청크 파일과 현재 청크 파일이 다릅니다")
    if meta["embedding_model"] != model:
        raise ValueError("색인을 만든 임베딩 모델과 현재 설정 모델이 다릅니다")
    if meta["chunk_count"] != len(chunks):
        raise ValueError("색인의 청크 개수가 현재 청크 파일과 다릅니다")

    chunk_ids: list[str] = []
    vectors: list[list[float]] = []
    for file_name in meta["batch_files"]:
        batch_path = index_dir / file_name
        batch = json.loads(batch_path.read_text(encoding="utf-8"))
        chunk_ids.extend(batch["chunk_ids"])
        vectors.extend(batch["vectors"])

    if chunk_ids != [chunk.chunk_id for chunk in chunks]:
        raise ValueError("색인의 청크 ID 또는 순서가 현재 청크 파일과 다릅니다")
    if any(len(vector) != meta["dimension"] for vector in vectors):
        raise ValueError("색인의 벡터 차원이 일치하지 않습니다")

    # SDK 자체 재시도는 끈다(max_retries=0): 재시도는 call_with_retry 한 곳에서 요청 시간 한도 안에서만 한다
    client = OpenAI(api_key=require("OPENAI_API_KEY"), max_retries=0)
    return VectorRetriever(chunks, vectors, make_query_embedder(client, model, meta["dimension"]))
