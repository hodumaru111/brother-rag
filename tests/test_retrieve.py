from datetime import datetime

import pytest

from brag.config import load_config
from brag.retrieve.bm25 import BM25Retriever
from brag.retrieve.hybrid import HybridRetriever
from brag.retrieve.vector import VectorRetriever
from brag.schemas import Chunk, RetrievalHit, Stage

MODEL = "HL-L2464DW"
OTHER_MODEL = "MFC-L2805DW"


def make_chunk(page: int, text: str, models: list[str] | None = None) -> Chunk:
    return Chunk(
        chunk_id=f"laser_ko:p{page:04d}:0001",
        document_id="laser_ko",
        document_type="laser_manual",
        applicable_models=models if models is not None else [MODEL],
        model_tag_source="document",
        title=text,
        page_start=page,
        page_end=page,
        source_url="https://example.invalid/manual.pdf",
        version="test",
        collected_at=datetime(2026, 11, 23),
        text=text,
    )


def make_hit(chunk: Chunk, rank: int) -> RetrievalHit:
    return RetrievalHit(
        chunk_id=chunk.chunk_id,
        rank=rank,
        score=1.0 / rank,
        document_id=chunk.document_id,
        page_start=chunk.page_start,
        page_end=chunk.page_end,
        applicable_models=chunk.applicable_models,
    )


def test_vector_order_and_model_filter():
    first = make_chunk(1, "첫 번째 근거")
    second = make_chunk(2, "두 번째 근거")
    other = make_chunk(3, "다른 모델 근거", [OTHER_MODEL])

    retriever = VectorRetriever(
        [first, second, other],
        [[1.0, 0.0], [0.8, 0.6], [0.9, 0.4359]],
        embed_query=lambda _query: [1.0, 0.0],
    )

    hits = retriever.search("질문", [MODEL], 5)

    assert [hit.chunk_id for hit in hits] == [first.chunk_id, second.chunk_id]
    assert [hit.rank for hit in hits] == [1, 2]
    assert hits[0].score > hits[1].score
    assert len(retriever.search("질문", [MODEL], 1)) == 1


@pytest.mark.parametrize("multi_dict", [True, False])
def test_bm25_keyword_and_model_filter(multi_dict):
    toner = make_chunk(1, "토너 카트리지 교체")
    paper = make_chunk(2, "용지 걸림 해결")
    other = make_chunk(3, "드럼 청소 방법", [OTHER_MODEL])
    retriever = BM25Retriever([toner, paper, other], kiwi_multi_dict=multi_dict)

    hits = retriever.search("카트리지", [MODEL], 5)

    assert [hit.chunk_id for hit in hits] == [toner.chunk_id]
    assert hits[0].rank == 1
    assert retriever.search("카트리지", [OTHER_MODEL], 5) == []


def test_hybrid_combines_and_ranks_same_chunk_once():
    first = make_chunk(1, "첫 번째")
    shared = make_chunk(2, "공통")
    third = make_chunk(3, "세 번째")

    class FakeRetriever:
        def __init__(self, hits: list[RetrievalHit]) -> None:
            self.hits = hits

        def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
            return self.hits[:top_k]

    vector = FakeRetriever([make_hit(first, 1), make_hit(shared, 2)])
    bm25 = FakeRetriever([make_hit(shared, 1), make_hit(third, 2)])
    retriever = HybridRetriever(vector, bm25, vector_k=2, bm25_k=2, rrf_k=60)

    stages = retriever.search_stages("질문", [MODEL], 2)

    assert set(stages) == {Stage.VECTOR, Stage.BM25, Stage.HYBRID}
    assert [hit.chunk_id for hit in stages[Stage.HYBRID]] == [
        shared.chunk_id,
        first.chunk_id,
    ]
    assert [hit.rank for hit in stages[Stage.HYBRID]] == [1, 2]


def test_base_config_turns_off_kiwi_multi_dict():
    # 1GB VM 메모리 대응. 다시 켜려면 실험 설정에서 true 로 덮어쓴다
    assert load_config("configs/base.yaml")["retrieval"]["bm25"]["kiwi_multi_dict"] is False
