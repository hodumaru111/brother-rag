"""로컬 cross-encoder 재정렬: 모델 없이 점수 정렬 규칙만 확인한다."""

from datetime import UTC, datetime

from brag.retrieve.cross_rerank import CrossEncoderReranker
from brag.schemas import Chunk


class _FakeModel:
    def __init__(self, scores):
        self.scores = scores
        self.seen = None

    def predict(self, pairs, **_):
        self.seen = pairs
        return self.scores


def _chunk(i: int, text: str) -> Chunk:
    return Chunk(
        chunk_id=f"sample:p{i:04d}:0001",
        document_id="sample",
        document_type="laser_manual",
        applicable_models=["HL-L2464DW"],
        model_tag_source="section",
        title="Synthetic manual",
        page_start=i,
        page_end=i,
        source_url="",
        version="test",
        collected_at=datetime(2026, 1, 1, tzinfo=UTC),
        text=text,
    )


def _reranker(scores, max_chars=5):
    rr = CrossEncoderReranker.__new__(CrossEncoderReranker)
    rr.candidate_k, rr.max_chars, rr.batch_size = 3, max_chars, 2
    rr.model = _FakeModel(scores)
    return rr


def test_sorted_by_score_ties_keep_search_order():
    chunks = [_chunk(1, "aaaaaaaa"), _chunk(2, "b"), _chunk(3, "c")]
    rr = _reranker([0.1, 0.9, 0.1])
    out = rr.rerank("q", chunks)
    assert [c.page_start for c in out] == [2, 1, 3]
    assert rr.model.seen[0] == ("q", "aaaaa")  # max_chars 로 자른 본문만 넣는다


def test_single_chunk_skips_model():
    rr = _reranker([])
    one = [_chunk(1, "a")]
    assert rr.rerank("q", one) == one
    assert rr.model.seen is None
