"""Kiwi 토큰화와 BM25를 사용한 키워드 검색."""

from __future__ import annotations

from kiwipiepy import Kiwi
from rank_bm25 import BM25Okapi

from brag.schemas import Chunk, RetrievalHit

PUNCTUATION_TAGS = {"SF", "SP", "SS", "SE", "SO", "SW", "SB"}


class BM25Retriever:
    def __init__(self, chunks: list[Chunk], *, kiwi_multi_dict: bool = True) -> None:
        if not chunks:
            raise ValueError("BM25 검색에 사용할 청크가 없습니다")

        self.chunks = chunks
        # 다중어 사전을 끄면 Kiwi 메모리가 약 180MB 준다 (1GB VM 대응, configs bm25.kiwi_multi_dict)
        self.kiwi = Kiwi(load_multi_dict=kiwi_multi_dict)
        tokenized_chunks = [self._tokenize(chunk.text) for chunk in chunks]
        self.index = BM25Okapi(tokenized_chunks)

    def _tokenize(self, text: str) -> list[str]:
        return [
            token.form.lower()
            for token in self.kiwi.tokenize(text)
            if token.form.strip()
            and token.tag not in PUNCTUATION_TAGS
            and not token.tag.startswith(("J", "E"))
        ]

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        query_tokens = self._tokenize(query)
        if not query_tokens or top_k < 1:
            return []

        scores = self.index.get_scores(query_tokens)
        wanted_models = set(models)

        scored = [
            (float(scores[index]), chunk)
            for index, chunk in enumerate(self.chunks)
            if float(scores[index]) > 0
            and (not wanted_models or wanted_models.intersection(chunk.applicable_models))
        ]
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
