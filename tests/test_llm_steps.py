"""추가 LLM 단계(질문 분해·LLM 리랭킹·답변 검증) 테스트 — 가짜 LLM·가짜 청크 (네트워크 없음)."""

from __future__ import annotations

import pytest
from test_pipeline import C1, C2, C3, IN_SCOPE, Q, _cfg, _hit, _pipe

from brag.generate import llm_steps
from brag.generate.generator import generate_answer
from brag.generate.llm import FakeBackend, LLMClient
from brag.runtime import Deadline
from brag.schemas import Stage, Status

LLM_CFG = "configs/experiments/B_hybrid_minmax_rerank_v4_k8_llm.yaml"


def _client(replies):
    cfg = _cfg()
    backend = FakeBackend(list(replies))
    return LLMClient(cfg, backend=backend), backend


# ───────────── 질문 분해 ─────────────
def test_decompose_none_keeps_question_only():
    client, _ = _client(["NONE"])
    queries, calls, dropped = llm_steps.decompose(
        Q, client, Deadline(5), prompt="rewrite_v1", max_queries=3
    )
    assert queries == [Q] and [c.purpose for c in calls] == ["rewrite"] and dropped == 0


def test_decompose_parses_lines_dedupes_and_caps():
    client, backend = _client(['- A 무게\n2) B 무게\nB 무게\n"C 무게"\nD 무게'])
    queries, _, _ = llm_steps.decompose(Q, client, Deadline(5), prompt="rewrite_v1", max_queries=3)
    # 원 질문 + 최대 3개, 번호·따옴표 제거, 중복 제거
    assert queries == [Q, "A 무게", "B 무게", "C 무게"]
    assert Q in backend.calls[0] and "최대 3개" in backend.calls[0]


def test_decompose_failure_falls_back_with_calls():
    client, _ = _client([RuntimeError("x"), RuntimeError("y")])
    queries, calls, _ = llm_steps.decompose(
        Q, client, Deadline(5), prompt="rewrite_v1", max_queries=3
    )
    assert queries == [Q] and calls and all(c.error for c in calls)


def test_decompose_drops_queries_that_add_models_or_values():
    """원질문에 없는 모델 코드·숫자를 넣은 검색어는 버린다 (#75 B 리뷰 2)."""
    client, _ = _client(
        [f"{IN_SCOPE} 피크 전력\nHL-L2464DW 피크 전력\n{IN_SCOPE} 피크 920 W\n피크 소비 전력 사양"]
    )
    queries, _, dropped = llm_steps.decompose(
        Q, client, Deadline(5), prompt="rewrite_v2", max_queries=4
    )
    assert queries == [Q, f"{IN_SCOPE} 피크 전력", "피크 소비 전력 사양"] and dropped == 2


@pytest.mark.parametrize(
    "query, ok",
    [
        (f"{IN_SCOPE} 소비 전력", True),
        ("소비 전력 사양", True),
        ("HL-L2464DW 소비 전력", False),  # 다른 대상 모델
        ("MFC-L2750DW 소비 전력", False),  # 범위 밖 모델
        (f"{IN_SCOPE} 소비 전력 920", False),  # 질문에 없는 값
    ],
)
def test_keeps_scope(query, ok):
    assert llm_steps.keeps_scope(query, Q) is ok


# ───────────── LLM 리랭킹 ─────────────
def test_select_follows_llm_order_and_fills_rest():
    client, backend = _client(["3, 1"])
    chunks, calls, ok = llm_steps.select(
        Q, [IN_SCOPE], [C1, C2, C3], client, Deadline(5), prompt="rerank_v1", keep=3, max_chars=5
    )
    assert ok and chunks == [C3, C1, C2] and [c.purpose for c in calls] == ["rerank"]
    # max_chars 로 후보 본문을 자름
    assert "소비 전" in backend.calls[0] and "소비 전력 본문" not in backend.calls[0]


def test_select_failure_keeps_original_order():
    client, _ = _client([RuntimeError("x"), RuntimeError("y")])
    chunks, calls, ok = llm_steps.select(
        Q, [IN_SCOPE], [C1, C2, C3], client, Deadline(5), prompt="rerank_v1", keep=2, max_chars=50
    )
    assert not ok and chunks == [C1, C2] and calls


@pytest.mark.parametrize("reply", ["3, 1, 9", "3, 1, 3", "근거 3, 1", "3\n1", "", "0, 1", "[3, 1]"])
def test_select_invalid_output_falls_back_and_keeps_calls(reply):
    """후보 밖 번호·중복·형식 오류면 재정렬로 쓰지 않고 원래 순위로 돌아가며 호출은 기록 (#75 B 리뷰 1)."""
    client, _ = _client([reply])
    chunks, calls, ok = llm_steps.select(
        Q, [IN_SCOPE], [C1, C2, C3], client, Deadline(5), prompt="rerank_v1", keep=2, max_chars=50
    )
    assert not ok and chunks == [C1, C2] and [c.purpose for c in calls] == ["rerank"]


# ───────────── 답변 검증 ─────────────
def test_verify_replaces_draft_and_result_is_validated():
    client, backend = _client(["초안 920 W [1].", "피크 약 920 W입니다 [2]."])
    res = generate_answer(
        Q, [C1, C2], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1"
    )
    assert res.status == Status.ANSWERED and res.citations == [C2.chunk_id]
    assert [c.purpose for c in res.llm_calls] == ["generate", "other"]
    assert "초안 920 W [1]." in backend.calls[1]  # 검증 프롬프트에 초안이 그대로 들어감


def test_verify_can_turn_draft_into_refusal():
    client, _ = _client(["추정하면 약 3만원 [1].", "INSUFFICIENT_EVIDENCE"])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.INSUFFICIENT_EVIDENCE and len(res.llm_calls) == 2


def test_verify_skipped_for_refusal_draft():
    client, backend = _client(["INSUFFICIENT_EVIDENCE"])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.INSUFFICIENT_EVIDENCE and len(backend.calls) == 1


def test_verify_bad_citation_falls_back_to_valid_draft():
    """검증 답이 넣지 않은 근거 번호를 인용하면 형식이 맞는 초안을 쓴다 (검증 때문에 오류가 되지 않게)."""
    client, _ = _client(["920 W [1].", "920 W [7]."])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.ANSWERED and res.answer == "920 W." and len(res.llm_calls) == 2


def test_verify_without_citation_falls_back_to_valid_draft():
    client, _ = _client(["920 W [1].", "920 W 입니다."])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.ANSWERED and res.citations == [C1.chunk_id]


def test_both_draft_and_verify_bad_citation_is_error():
    client, _ = _client(["920 W [5].", "920 W [7]."])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "citation"


def test_verify_failure_keeps_draft():
    client, _ = _client(["920 W [1].", RuntimeError("x"), RuntimeError("y")])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.ANSWERED and res.answer == "920 W." and len(res.llm_calls) >= 2


# ───────────── 파이프라인 연결 ─────────────
class QueryRetriever:
    """검색어별로 다른 hits 를 돌려준다 (하위 검색어 합치기 확인용)."""

    def __init__(self, by_query):
        self.by_query = by_query
        self.queries: list[str] = []

    def search(self, query, models, top_k):
        self.queries.append(query)
        return self.by_query.get(query, [])


def _llm_cfg(**opt):
    cfg = _cfg()
    cfg["optimization"] = {
        "rewrite": {"enabled": False, "method": "llm", "max_queries": 3, "max_hits": 20},
        "llm_rerank": {"enabled": False, "candidates": 20, "max_chars": 1500},
        "verify": {"enabled": False},
        **opt,
    }
    return cfg


def test_rewrite_merges_subquery_hits_and_records_calls():
    cfg = _llm_cfg(rewrite={"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20})
    retr = QueryRetriever({Q: [_hit(C1, 1), _hit(C2, 2)], "용지": [_hit(C3, 1), _hit(C1, 2)]})
    pipe, _, _ = _pipe(("용지", "피크 약 920 W [1]."), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    assert retr.queries == [Q, "용지"] and res.rewritten_query == "용지"
    final = next(iter(res.retrieval.values()))
    assert [h.chunk_id for h in final] == [
        C1.chunk_id,
        C3.chunk_id,
        C2.chunk_id,
    ]  # 번갈아, 중복 제거
    assert [h.rank for h in final] == [1, 2, 3]
    assert [c.purpose for c in res.llm_calls] == ["rewrite", "generate"]  # usage 합산 대상


def test_llm_rerank_picks_context_and_records_call():
    cfg = _llm_cfg(llm_rerank={"enabled": True, "candidates": 20, "max_chars": 1500})
    cfg["top_k_final"] = 1
    retr = QueryRetriever({Q: [_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)]})
    pipe, _, backend = _pipe(("2", "전원 [1]."), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    assert res.citations == [C2.chunk_id]  # LLM 이 고른 C2 만 생성에 들어감
    assert "[1] 전원" in backend.calls[1]
    assert [c.purpose for c in res.llm_calls] == ["rerank", "generate"]


def test_rewrite_calls_kept_when_retrieval_fails():
    cfg = _llm_cfg(rewrite={"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20})

    class Boom:
        def search(self, *a):
            raise RuntimeError("index down")

    pipe, _, _ = _pipe(("NONE",), cfg=cfg, retriever=Boom())
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.RETRIEVAL_ERROR and [c.purpose for c in res.llm_calls] == [
        "rewrite"
    ]


def test_steps_off_by_default_no_extra_calls():
    pipe, _, backend = _pipe()
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.ANSWERED and len(backend.calls) == 1
    assert pipe.rewrite is None and pipe.llm_rerank is None and pipe.verify_prompt is None


def test_llm_experiment_config_enables_all_steps():
    from brag.config import load_config

    cfg = load_config(LLM_CFG)
    o = cfg["optimization"]
    assert o["rewrite"]["enabled"] and o["rewrite"]["method"] == "llm"
    assert o["llm_rerank"]["enabled"] and o["verify"]["enabled"]
    assert cfg["generation"]["reasoning_effort"] == "medium" and cfg["top_k_final"] == 8
    assert cfg["retrieval"]["rerank"]["top_n"] == 20 and o["rewrite"]["prompt"] == "rewrite_v2"
    assert o["rewrite"]["vector_extra"] == 10 and o["llm_rerank"]["candidates"] == 40
    pipe = _pipe(cfg={**_cfg(), "optimization": o})[0]  # 프롬프트 파일이 있어 시작 시 실패하지 않음
    assert pipe.verify_prompt == "verify_v1"


@pytest.mark.parametrize("step", ["rewrite", "llm_rerank", "verify"])
def test_missing_step_prompt_fails_at_startup(step):
    opt = (
        {"rewrite": {"enabled": True, "method": "llm"}}
        if step == "rewrite"
        else {step: {"enabled": True}}
    )
    opt[step]["prompt"] = "no_such_prompt"
    with pytest.raises(FileNotFoundError):
        _pipe(cfg=_llm_cfg(**opt))


class VectorStageRetriever:
    """검색어마다 vector·rerank 단계를 따로 돌려준다 (벡터 후보 추가 확인용)."""

    def __init__(self, by_query):
        self.by_query = by_query

    def search_stages(self, query, models, top_k):
        rerank, vector = self.by_query[query]
        return {Stage.RERANK: rerank, Stage.VECTOR: vector}


def _stage_cfg(**opt):
    cfg = _llm_cfg(**opt)
    cfg["retrieval"] = {**cfg["retrieval"], "stages": ["vector", "rerank"], "rerank": {"top_n": 20}}
    return cfg


def test_vector_extra_adds_vector_hits_from_each_query():
    rw = {"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20, "vector_extra": 1}
    retr = VectorStageRetriever(
        {Q: ([_hit(C1, 1)], [_hit(C2, 1), _hit(C1, 2)]), "용지": ([_hit(C1, 1)], [_hit(C3, 1)])}
    )
    pipe, _, _ = _pipe(("용지", "피크 920 W [1]."), cfg=_stage_cfg(rewrite=rw), retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    final = [h.chunk_id for h in res.retrieval[Stage.RERANK]]
    assert final == [C1.chunk_id, C2.chunk_id, C3.chunk_id]  # 최종 후보 + 검색어별 벡터 1위
    assert res.retrieval[Stage.VECTOR][0].chunk_id == C2.chunk_id  # 다른 단계는 원 질문 결과 그대로


def test_vector_extra_without_subqueries_still_adds_vector_hits():
    rw = {"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20, "vector_extra": 1}
    retr = VectorStageRetriever({Q: ([_hit(C1, 1)], [_hit(C3, 1)])})
    pipe, _, _ = _pipe(("NONE", "피크 920 W [1]."), cfg=_stage_cfg(rewrite=rw), retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    assert [h.chunk_id for h in res.retrieval[Stage.RERANK]] == [C1.chunk_id, C3.chunk_id]


def test_llm_pick_moves_to_front_of_final_hits():
    cfg = _stage_cfg(llm_rerank={"enabled": True, "candidates": 20, "max_chars": 1500})
    cfg["top_k_final"] = 1
    retr = VectorStageRetriever({Q: ([_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)], [])})
    pipe, _, _ = _pipe(("3", "용지 걸림 [1]."), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    assert [h.chunk_id for h in res.retrieval[Stage.RERANK]] == [
        C3.chunk_id,
        C1.chunk_id,
        C2.chunk_id,
    ]
    assert [h.rank for h in res.retrieval[Stage.RERANK]] == [1, 2, 3]
    assert res.citations == [C3.chunk_id]


def test_trace_records_candidates_selection_and_context():
    rw = {"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20, "vector_extra": 0}
    lr = {"enabled": True, "candidates": 20, "max_chars": 1500}
    cfg = _stage_cfg(rewrite=rw, llm_rerank=lr)
    cfg["top_k_final"] = 1
    retr = VectorStageRetriever({Q: ([_hit(C1, 1), _hit(C2, 2)], []), "용지": ([_hit(C3, 1)], [])})
    pipe, _, _ = _pipe(("용지\nHL-L2464DW 용지", "3", "용지 걸림 [1]."), cfg=cfg, retriever=retr)
    trace: dict = {}
    pipe.answer(Q, Deadline(5), trace)
    assert trace == {
        "subqueries_dropped": 1,
        "candidates": [C1.chunk_id, C3.chunk_id, C2.chunk_id],
        "llm_rerank_ok": True,
        "context": [C2.chunk_id],
    }


def test_expired_deadline_skips_steps_and_is_timeout():
    """전체 시간 한도가 끝났으면 리랭킹 실패를 원래 순위로 덮지 않고 timeout 으로 기록 (#75 B 리뷰 1)."""
    lr = {"enabled": True, "candidates": 20, "max_chars": 1500}
    cfg = _stage_cfg(llm_rerank=lr)
    cfg["top_k_final"] = 1
    retr = VectorStageRetriever({Q: ([_hit(C1, 1), _hit(C2, 2)], [])})
    pipe, _, backend = _pipe(("1", "답 [1]."), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(0))
    assert res.status == Status.TIMEOUT and backend.calls == []


def test_refusal_draft_is_not_sent_to_verify():
    """초안이 거부면 검증을 건너뛴다 (근거 없이 답을 만들어 내지 않게). 모의 100·DEV50 실행에서 정답형 거부 0건."""
    client, backend = _client(["INSUFFICIENT_EVIDENCE", "920 W [1]."])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.INSUFFICIENT_EVIDENCE and len(backend.calls) == 1
