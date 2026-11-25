"""로컬 cross-encoder 재정렬: 모델 없이 점수 정렬 규칙만 확인한다."""

from datetime import UTC, datetime

from brag.retrieve.cross_rerank import CrossEncoderReranker, ensure_models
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
    rr.search_weight = 0.0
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


def test_search_weight_keeps_strong_search_hit():
    # 검색 1위(0번)가 재정렬 점수로는 2위지만, 검색 순위를 섞으면 1위를 지킨다
    chunks = [_chunk(1, "a"), _chunk(2, "b"), _chunk(3, "c")]
    pure = _reranker([0.8, 0.9, 0.0])
    assert [c.page_start for c in pure.rerank("q", chunks)] == [2, 1, 3]
    mixed = _reranker([0.8, 0.9, 0.0])
    mixed.search_weight = 0.3
    assert [c.page_start for c in mixed.rerank("q", chunks)] == [1, 2, 3]


def test_ensure_models_swaps_in_missing_model():
    chunks = [
        _chunk(1, "DCP-T530DW 메뉴"),
        _chunk(2, "DCP-T530DW 초기화"),
        _chunk(3, "공통 설명"),
        _chunk(4, "MFC-T930DW 네트워크초기화"),
    ]
    out = ensure_models(chunks, ["DCP-T530DW", "MFC-T930DW"], k=3, per_model=1)
    assert [c.page_start for c in out[:3]] == [1, 2, 4]  # 가장 낮은 순위(3번)와 바꾼다
    assert [c.page_start for c in out[3:]] == [3]


def test_ensure_models_keeps_other_models_quota():
    chunks = [
        _chunk(1, "DCP-T530DW"),
        _chunk(2, "공통"),
        _chunk(3, "MFC-T930DW"),
    ]
    # 상위 1개뿐이면 DCP-T530DW 몫을 지키려고 바꾸지 않는다
    out = ensure_models(chunks, ["DCP-T530DW", "MFC-T930DW"], k=1, per_model=1)
    assert out[0].page_start == 1


def test_ensure_models_single_model_or_off_is_noop():
    chunks = [_chunk(1, "a"), _chunk(2, "MFC-T930DW")]
    assert ensure_models(chunks, ["MFC-T930DW"], k=1, per_model=1) == chunks
    assert ensure_models(chunks, ["DCP-T530DW", "MFC-T930DW"], k=1, per_model=0) == chunks
