from datetime import datetime

import pytest

from brag.config import load_config
from brag.retrieve.bm25 import BM25Retriever
from brag.retrieve.hybrid import HybridRetriever, minmax_fusion
from brag.retrieve.rerank import RuleReranker, _contains_phrase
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


def _scored(chunk: Chunk, rank: int, score: float) -> RetrievalHit:
    return make_hit(chunk, rank).model_copy(update={"score": score})


def test_minmax_fusion_weights_scores_not_ranks():
    a, b, c = make_chunk(1, "a"), make_chunk(2, "b"), make_chunk(3, "c")
    # vector: a 가 1위지만 점수 차가 작다 / bm25: b 가 압도적 1위
    vector = [_scored(a, 1, 0.50), _scored(b, 2, 0.49), _scored(c, 3, 0.40)]
    bm25 = [_scored(b, 1, 20.0), _scored(c, 2, 2.0), _scored(a, 3, 1.0)]

    fused = minmax_fusion([vector, bm25], [0.3, 0.7], top_k=3)

    assert [h.chunk_id for h in fused] == [b.chunk_id, a.chunk_id, c.chunk_id]
    assert [h.rank for h in fused] == [1, 2, 3]
    assert len(minmax_fusion([vector, bm25], [0.3, 0.7], top_k=2)) == 2


def test_minmax_fusion_handles_empty_and_equal_scores():
    a, b = make_chunk(1, "a"), make_chunk(2, "b")
    same = [_scored(a, 1, 1.0), _scored(b, 2, 1.0)]  # 점수가 모두 같아도 0으로 나누지 않는다

    fused = minmax_fusion([same, []], [0.5, 0.5], top_k=5)

    assert {h.chunk_id for h in fused} == {a.chunk_id, b.chunk_id}


def test_minmax_fusion_single_hit_retriever_still_counts():
    # BM25 가 1건만 찾은 경우: 점수 범위가 0 이라도 그 결과를 0점으로 버리지 않는다
    a, b, c, z = (make_chunk(i, s) for i, s in enumerate("abcz", 1))
    vector = [_scored(a, 1, 0.6), _scored(b, 2, 0.5), _scored(c, 3, 0.4)]
    bm25 = [_scored(z, 1, 12.0)]

    fused = minmax_fusion([vector, bm25], [0.3, 0.7], top_k=4)

    assert fused[0].chunk_id == z.chunk_id
    assert fused[0].score == pytest.approx(0.7)


def test_rule_rerank_promotes_matching_spec_phrase_without_new_hits():
    distractor = make_chunk(1, "작동 온도와 일반적인 보관 안내")
    evidence = make_chunk(2, "보관 온도 범위와 측정 조건")
    bm25 = BM25Retriever([distractor, evidence], kiwi_multi_dict=False)
    hybrid = HybridRetriever(None, bm25, vector_k=2, bm25_k=2, rrf_k=60)
    reranker = RuleReranker(hybrid, [distractor, evidence], candidate_k=2, phrase_bonus=0.25)
    candidates = [_scored(distractor, 1, 0.70), _scored(evidence, 2, 0.52)]

    ranked = reranker.rerank("제품의 보관 온도는?", candidates, 2)

    assert [hit.chunk_id for hit in ranked] == [evidence.chunk_id, distractor.chunk_id]
    assert [hit.rank for hit in ranked] == [1, 2]
    assert ranked[0].score == pytest.approx(0.77)
    assert reranker.rerank("다른 질문", candidates, 2) == candidates


def test_phrase_match_respects_korean_word_boundary_and_particles():
    assert _contains_phrase("보관 온도는 0도부터", "보관 온도")
    assert _contains_phrase("보관 온도의 범위", "보관 온도")
    assert not _contains_phrase("보관 온도계 부품", "보관 온도")
    assert not _contains_phrase("실내보관 온도는", "보관 온도")


def test_rule_rerank_does_not_boost_phrase_inside_another_noun():
    distractor = make_chunk(1, "보관 온도계 부품")
    evidence = make_chunk(2, "보관 온도는 0도부터 허용")
    bm25 = BM25Retriever([distractor, evidence], kiwi_multi_dict=False)
    hybrid = HybridRetriever(None, bm25, vector_k=2, bm25_k=2, rrf_k=60)
    reranker = RuleReranker(hybrid, [distractor, evidence], candidate_k=2, phrase_bonus=0.25)

    ranked = reranker.rerank(
        "보관 온도는?",
        [_scored(distractor, 1, 0.70), _scored(evidence, 2, 0.52)],
        2,
    )

    assert [hit.chunk_id for hit in ranked] == [evidence.chunk_id, distractor.chunk_id]
    assert ranked[0].score == pytest.approx(0.77)
    assert ranked[1].score == pytest.approx(0.70)


def test_rule_rerank_requires_existing_chunk_and_valid_settings():
    chunk = make_chunk(1, "보관 온도")
    bm25 = BM25Retriever([chunk], kiwi_multi_dict=False)
    hybrid = HybridRetriever(None, bm25, vector_k=1, bm25_k=1, rrf_k=60)
    with pytest.raises(ValueError, match="candidate_k"):
        RuleReranker(hybrid, [chunk], candidate_k=0, phrase_bonus=0.2)

    reranker = RuleReranker(hybrid, [chunk], candidate_k=1, phrase_bonus=0.2)
    missing = make_hit(make_chunk(2, "없는 청크"), 1)
    with pytest.raises(ValueError, match="후보 청크"):
        reranker.rerank("보관 온도", [missing], 1)


def test_rule_rerank_reports_all_stages_and_caps_final_hits():
    first = make_chunk(1, "작동 온도")
    second = make_chunk(2, "보관 온도")
    bm25 = BM25Retriever([first, second], kiwi_multi_dict=False)

    class FakeVector:
        def search(self, query, models, top_k):
            return [make_hit(first, 1), make_hit(second, 2)][:top_k]

    hybrid = HybridRetriever(FakeVector(), bm25, vector_k=2, bm25_k=2, rrf_k=60)
    reranker = RuleReranker(hybrid, [first, second], candidate_k=2, phrase_bonus=0.25)

    stages = reranker.search_stages("보관 온도", [MODEL], 1)

    assert set(stages) == {Stage.VECTOR, Stage.BM25, Stage.HYBRID, Stage.RERANK}
    assert len(stages[Stage.HYBRID]) == 2
    assert len(stages[Stage.RERANK]) == 1
    assert stages[Stage.RERANK] == reranker.search("보관 온도", [MODEL], 1)


def test_rule_rerank_prioritizes_followup_steps_in_matching_section():
    message = make_chunk(1, "필터 교체 후 오류 메시지")
    procedure = make_chunk(2, "필터 교체 후 뚜껑을 닫습니다").model_copy(
        update={"section": "필터 교체"}
    )
    bm25 = BM25Retriever([message, procedure], kiwi_multi_dict=False)
    hybrid = HybridRetriever(None, bm25, vector_k=2, bm25_k=2, rrf_k=60)
    reranker = RuleReranker(
        hybrid,
        [message, procedure],
        candidate_k=2,
        phrase_bonus=0.25,
        section_bonus=0.30,
    )

    ranked = reranker.rerank(
        "필터 교체 후에는 무엇을 해야 하나요?",
        [_scored(message, 1, 0.70), _scored(procedure, 2, 0.50)],
        2,
    )

    assert ranked[0].chunk_id == procedure.chunk_id


def test_rule_rerank_prioritizes_explicit_quantity_and_unit():
    description = make_chunk(1, "슬롯의 위치를 선택합니다")
    specification = make_chunk(2, "32 슬롯을 사용할 수 있습니다")
    bm25 = BM25Retriever([description, specification], kiwi_multi_dict=False)
    hybrid = HybridRetriever(None, bm25, vector_k=2, bm25_k=2, rrf_k=60)
    reranker = RuleReranker(
        hybrid,
        [description, specification],
        candidate_k=2,
        phrase_bonus=0,
        quantity_bonus=0.40,
    )

    ranked = reranker.rerank(
        "보관함 슬롯 수는 몇 개입니까?",
        [_scored(description, 1, 0.70), _scored(specification, 2, 0.40)],
        2,
    )

    assert ranked[0].chunk_id == specification.chunk_id


def test_hybrid_method_is_validated():
    with pytest.raises(ValueError):
        HybridRetriever(None, None, vector_k=1, bm25_k=1, rrf_k=60, method="unknown")


@pytest.mark.parametrize(
    ("path", "method"),
    [
        ("configs/experiments/B_hybrid.yaml", "rrf"),
        ("configs/experiments/B_hybrid_minmax.yaml", "minmax"),
    ],
)
def test_hybrid_configs_select_method(path, method):
    hybrid = load_config(path)["retrieval"]["hybrid"]
    assert hybrid.get("method", "rrf") == method
    if method == "minmax":
        assert hybrid["weights"]["vector"] + hybrid["weights"]["bm25"] == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("path", "method", "top_k_final"),
    [
        ("configs/experiments/B_hybrid.yaml", "rrf", 5),
        ("configs/experiments/B_hybrid_k8.yaml", "rrf", 8),
        ("configs/experiments/B_hybrid_minmax.yaml", "minmax", 5),
        ("configs/experiments/B_hybrid_minmax_k8.yaml", "minmax", 8),
    ],
)
def test_comparison_configs_differ_only_in_intended_values(path, method, top_k_final):
    # 100문항 비교(RRF·5 / RRF·8 / minmax·5 / minmax·8)용 설정: 결합 방식·top_k_final 외에는 같아야 한다
    cfg = load_config(path)
    base = load_config("configs/experiments/B_hybrid.yaml")
    assert cfg["retrieval"]["hybrid"].get("method", "rrf") == method
    assert cfg["top_k_final"] == top_k_final
    assert cfg["retrieval"]["bm25"]["kiwi_multi_dict"] is False
    for key in ("vector", "bm25"):
        assert cfg["retrieval"][key] == base["retrieval"][key]
    assert cfg["retrieval"]["stages"] == base["retrieval"]["stages"]
    assert cfg["retrieval"]["factory"] == base["retrieval"]["factory"]
    assert cfg["generation"] == base["generation"]
