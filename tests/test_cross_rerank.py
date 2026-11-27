"""로컬 cross-encoder 재정렬: 모델 없이 점수 정렬 규칙만 확인한다."""

from datetime import UTC, datetime

from brag.retrieve.cross_rerank import (
    CrossEncoderReranker,
    ensure_models,
    expand_neighbors,
    next_subchunks,
)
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


def _sub(page: int, seq: int) -> Chunk:
    c = _chunk(page, f"p{page} s{seq}")
    return c.model_copy(update={"chunk_id": f"sample:p{page:04d}:{seq:04d}"})


def test_expand_neighbors_adds_next_and_gap_of_same_page():
    selected = [_sub(5, 1), _sub(5, 3), _sub(9, 1)]
    pool = [*selected, _sub(5, 2), _sub(5, 4), _sub(9, 2), _sub(5, 5)]
    out = expand_neighbors(selected, pool, max_add=5)
    # 쪽 5: 빈 조각 2 + 다음 조각 4. 쪽 9 는 조각이 하나뿐이라 넣지 않는다
    assert [c.chunk_id for c in out] == ["sample:p0005:0002", "sample:p0005:0004"]


def test_expand_neighbors_respects_limit_pool_and_fact_rows():
    selected = [_sub(5, 1), _sub(5, 2)]
    assert expand_neighbors(selected, selected, max_add=2) == []  # 후보에 없으면 넣지 않는다
    assert expand_neighbors(selected, [*selected, _sub(5, 3)], max_add=0) == []
    facts = [_sub(5, 201), _sub(5, 202)]  # 표 사실 문장 순번(>200)은 이어지는 조각으로 보지 않는다
    assert expand_neighbors(facts, [*facts, _sub(5, 203)], max_add=2) == []


def test_next_subchunks_adds_next_even_for_single_pick():
    store = {c.chunk_id: c for c in (_sub(5, 2), _sub(9, 2), _sub(9, 3))}
    selected = [_sub(5, 1), _sub(9, 2), _sub(9, 1)]
    out = next_subchunks(selected, store.get, max_add=3)
    # 쪽 5 는 조각 하나만 뽑혀도 다음 조각 2를 더한다. 9:2 는 이미 있으니 9:3 만, 9:1 의 다음(9:2)은 중복이라 건너뜀
    assert [c.chunk_id for c in out] == ["sample:p0005:0002", "sample:p0009:0003"]


def test_next_subchunks_limit_missing_and_fact_rows():
    store = {c.chunk_id: c for c in (_sub(5, 2), _sub(6, 2), _sub(5, 202))}
    assert [c.chunk_id for c in next_subchunks([_sub(5, 1), _sub(6, 1)], store.get, 1)] == [
        "sample:p0005:0002"
    ]
    assert next_subchunks([_sub(5, 1)], store.get, 0) == []
    assert next_subchunks([_sub(7, 1)], store.get, 2) == []  # 저장소에 없으면 넣지 않는다
    assert next_subchunks([_sub(5, 201)], store.get, 2) == []  # 표 사실 문장(>200)은 대상 아님


def test_quantize_option_validation_and_kwargs(monkeypatch):
    import sys
    import types

    import pytest

    seen = {}

    class FakeCE:
        def __init__(self, model, **kw):
            seen.update(kw)

    monkeypatch.setitem(
        sys.modules, "sentence_transformers", types.SimpleNamespace(CrossEncoder=FakeCE)
    )
    monkeypatch.setitem(
        sys.modules,
        "transformers",
        types.SimpleNamespace(BitsAndBytesConfig=lambda **k: ("bnb", k)),
    )
    with pytest.raises(ValueError, match="quantize"):
        CrossEncoderReranker("m", candidate_k=3, max_chars=10, quantize="int4")
    CrossEncoderReranker("m", candidate_k=3, max_chars=10)
    assert "model_kwargs" not in seen  # 기본(양자화 없음)은 기존 호출 그대로
    CrossEncoderReranker("m", candidate_k=3, max_chars=10, device="cuda", quantize="int8")
    assert seen["model_kwargs"] == {"quantization_config": ("bnb", {"load_in_8bit": True})}
    assert seen["device"] == "cuda"
