"""추가 LLM 단계(질문 분해·LLM 리랭킹·답변 검증) 테스트 — 가짜 LLM·가짜 청크 (네트워크 없음)."""

from __future__ import annotations

import json

import pytest
from test_pipeline import C1, C2, C3, IN_SCOPE, Q, _cfg, _hit, _pipe

from brag.generate import llm_steps
from brag.generate.generator import generate_answer
from brag.generate.llm import FakeBackend, LLMClient
from brag.generate.store import ChunkStore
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


def _ranked(*numbers: int) -> str:
    """B 의 LLMReranker 출력 형식: 고른 후보 번호(검색 후보 순서, 1부터)만 담은 JSON."""
    return json.dumps({"ids": list(numbers)})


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
    cfg = _llm_cfg(
        llm_rerank={"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 0}
    )
    cfg["top_k_final"] = 1
    retr = QueryRetriever({Q: [_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)]})
    pipe, _, backend = _pipe((_ranked(2), "전원 [1]."), cfg=cfg, retriever=retr)  # 2번 = C2
    res = pipe.answer(Q, Deadline(5))
    assert res.citations == [C2.chunk_id]  # LLM 1위 C2 만 생성에 들어감
    assert "[1] 전원" in backend.calls[1]
    assert [c.purpose for c in res.llm_calls] == ["rerank", "generate"]
    # B 의 LLMReranker 프롬프트: 후보를 번호(no)로 JSON 에 담아 보냄 (chunk_id 는 보내지 않음)
    assert '"no": 3' in backend.calls[0] and C3.chunk_id not in backend.calls[0]


@pytest.mark.parametrize(
    "reply",
    [
        "2",  # JSON 아님
        _ranked(2, 1),  # 선택 개수 초과 (top_k_final 1)
        _ranked(2, 2),  # 중복
        _ranked(9),  # 없는 번호
        json.dumps({"chunk_ids": [C2.chunk_id]}),  # 예전 형식
    ],
)
def test_llm_rerank_invalid_output_keeps_order_and_calls(reply):
    """형식이 틀리면 원래 순위로 생성하고, 리랭크 호출은 usage 합산을 위해 남긴다."""
    cfg = _llm_cfg(
        llm_rerank={"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 0}
    )
    cfg["top_k_final"] = 1
    retr = QueryRetriever({Q: [_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)]})
    pipe, _, _ = _pipe((reply, "답 [1]."), cfg=cfg, retriever=retr)
    trace: dict = {}
    res = pipe.answer(Q, Deadline(5), trace)
    assert res.citations == [C1.chunk_id] and trace["llm_rerank_ok"] is False
    assert [c.purpose for c in res.llm_calls] == ["rerank", "generate"]


def test_llm_rerank_call_failure_keeps_order_and_failed_attempts():
    cfg = _llm_cfg(
        llm_rerank={"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 0}
    )
    cfg["top_k_final"] = 1
    retr = QueryRetriever({Q: [_hit(C1, 1), _hit(C2, 2)]})
    pipe, _, _ = _pipe((RuntimeError("x"), "답 [1]."), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    assert res.citations == [C1.chunk_id]
    rerank = [c for c in res.llm_calls if c.purpose == "rerank"]
    assert rerank and all(c.error for c in rerank)


def test_llm_rerank_skipped_when_little_time_left():
    """남은 시간이 min_remaining_s 이하면 리랭크를 부르지 않고 원래 순위로 생성한다."""
    lr = {"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 100}
    cfg = _llm_cfg(llm_rerank=lr)
    cfg["top_k_final"] = 1
    retr = QueryRetriever({Q: [_hit(C1, 1), _hit(C2, 2)]})
    pipe, _, backend = _pipe(("답 [1].",), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(5))
    assert res.citations == [C1.chunk_id] and len(backend.calls) == 1


def test_llm_rerank_bad_settings_fail_at_startup():
    """후보 수가 top_k_final 보다 작으면 B 의 LLMReranker 가 시작할 때 거부한다."""
    cfg = _llm_cfg(
        llm_rerank={"enabled": True, "candidates": 1, "max_chars": 1500, "min_remaining_s": 0}
    )
    cfg["top_k_final"] = 2
    with pytest.raises(ValueError, match="candidate_k"):
        _pipe(cfg=cfg)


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


@pytest.mark.parametrize("step", ["rewrite", "verify"])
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
    cfg = _stage_cfg(
        llm_rerank={"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 0}
    )
    cfg["top_k_final"] = 1
    retr = VectorStageRetriever({Q: ([_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)], [])})
    pipe, _, _ = _pipe((_ranked(3), "용지 걸림 [1]."), cfg=cfg, retriever=retr)  # 3번 = C3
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
    lr = {"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 0}
    cfg = _stage_cfg(rewrite=rw, llm_rerank=lr)
    cfg["top_k_final"] = 1
    retr = VectorStageRetriever({Q: ([_hit(C1, 1), _hit(C2, 2)], []), "용지": ([_hit(C3, 1)], [])})
    pipe, _, _ = _pipe(
        ("용지\nHL-L2464DW 용지", _ranked(3), "용지 걸림 [1]."),
        cfg=cfg,
        retriever=retr,  # 후보 C1, C3, C2 중 3번 = C2
    )
    trace: dict = {}
    pipe.answer(Q, Deadline(5), trace)
    assert trace == {
        "subqueries_dropped": 1,
        "search_ranked": [C1.chunk_id, C3.chunk_id, C2.chunk_id],  # 하위 검색어 합친 최종 단계 순위
        "candidates": [C1.chunk_id, C3.chunk_id, C2.chunk_id],
        "llm_rerank_ok": True,
        "context": [C2.chunk_id],
    }


def test_expired_deadline_skips_steps_and_is_timeout():
    """전체 시간 한도가 끝났으면 리랭킹 실패를 원래 순위로 덮지 않고 timeout 으로 기록 (#75 B 리뷰 1)."""
    lr = {"enabled": True, "candidates": 20, "max_chars": 1500, "min_remaining_s": 0}
    cfg = _stage_cfg(llm_rerank=lr)
    cfg["top_k_final"] = 1
    retr = VectorStageRetriever({Q: ([_hit(C1, 1), _hit(C2, 2)], [])})
    pipe, _, backend = _pipe((_ranked(1, 2), "답 [1]."), cfg=cfg, retriever=retr)
    res = pipe.answer(Q, Deadline(0))
    assert res.status == Status.TIMEOUT and backend.calls == []


def test_refusal_draft_is_not_sent_to_verify():
    """초안이 거부면 검증을 건너뛴다 (근거 없이 답을 만들어 내지 않게). 모의 100·DEV50 실행에서 정답형 거부 0건."""
    client, backend = _client(["INSUFFICIENT_EVIDENCE", "920 W [1]."])
    res = generate_answer(Q, [C1], [IN_SCOPE], Deadline(5), client, "v4", verify_prompt="verify_v1")
    assert res.status == Status.INSUFFICIENT_EVIDENCE and len(backend.calls) == 1


# ───────────── 문서별 후보 보장 (optimization.doc_coverage) ─────────────
def _qsg_chunk():
    from test_pipeline import _chunk

    return _chunk("qsg_laser_ko:p0002:0001", "빠른 설정 가이드 (흑백 레이저)")


class FakeVectorIndex:
    """벡터 검색기 흉내: 정해 둔 순서로 돌려주고 질문 모델 필터만 적용한다."""

    def __init__(self, ranked, fail=False):
        self.chunks = ranked
        self.vectors = [[0.0]] * len(ranked)
        self.fail = fail

    def search(self, query, models, top_k):
        if self.fail:
            raise RuntimeError("embedding down")
        keep = [c for c in self.chunks if not models or set(models) & set(c.applicable_models)]
        return [_hit(c, i) for i, c in enumerate(keep[:top_k], 1)]


class CoverageRetriever(QueryRetriever):
    """B 의 규칙 재정렬 검색기처럼 hybrid.vector 아래에 벡터 검색기를 둔다."""

    def __init__(self, by_query, index):
        super().__init__(by_query)
        self.hybrid = type("H", (), {"vector": index})()


def _cov_cfg(candidates=20, per_doc=1, **opt):
    lr = {"enabled": True, "candidates": candidates, "max_chars": 1500, "min_remaining_s": 0}
    cfg = _llm_cfg(llm_rerank=lr, doc_coverage={"enabled": True, "per_doc": per_doc}, **opt)
    cfg["top_k_final"] = 1
    return cfg


def _cov_store(*extra):
    from test_pipeline import STORE

    return ChunkStore([STORE.get(i) for i in STORE._by_id] + list(extra))


def test_doc_coverage_adds_missing_document_top_chunk_and_it_can_be_cited():
    qsg = _qsg_chunk()
    index = FakeVectorIndex(
        [C1, qsg, C2]
    )  # 문서별 1위: laser_ko=C1(이미 후보), qsg_laser_ko=qsg(빠짐)
    retr = CoverageRetriever({Q: [_hit(C1, 1), _hit(C2, 2)]}, index)
    # 후보 [C1, C2, qsg] 중 3번(qsg)을 고르고, 그 근거로 답한다
    pipe, _, _ = _pipe(
        (_ranked(3), "가이드 절차 [1]."), cfg=_cov_cfg(), retriever=retr, store=_cov_store(qsg)
    )
    trace: dict = {}
    res = pipe.answer(Q, Deadline(5), trace)
    assert trace["coverage_added"] == [qsg.chunk_id]
    assert trace["candidates"] == [C1.chunk_id, C2.chunk_id, qsg.chunk_id]
    assert res.status == Status.ANSWERED and res.citations == [qsg.chunk_id]
    final = [h.chunk_id for h in next(iter(res.retrieval.values()))]
    assert final[0] == qsg.chunk_id and set(final) == {C1.chunk_id, C2.chunk_id, qsg.chunk_id}


def test_doc_coverage_keeps_candidate_limit_by_replacing_lowest_ranked():
    qsg = _qsg_chunk()
    index = FakeVectorIndex([qsg, C1])
    retr = CoverageRetriever({Q: [_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)]}, index)
    pipe, _, _ = _pipe(
        (_ranked(1), "답 [1]."), cfg=_cov_cfg(candidates=2), retriever=retr, store=_cov_store(qsg)
    )
    trace: dict = {}
    pipe.answer(Q, Deadline(5), trace)
    assert trace["candidates"] == [C1.chunk_id, qsg.chunk_id]  # 후보 상한 2 유지, C2 자리에 보강


def test_doc_coverage_respects_question_model_filter():
    """질문 모델에 맞지 않는 문서 청크는 보장 대상이 아니다 (벡터 검색기와 같은 모델 필터)."""
    from test_pipeline import OTHER

    index = FakeVectorIndex([OTHER, C1])  # OTHER 는 다른 대상 모델 전용
    retr = CoverageRetriever({Q: [_hit(C1, 1), _hit(C2, 2)]}, index)
    pipe, _, _ = _pipe((_ranked(1), "답 [1]."), cfg=_cov_cfg(), retriever=retr)
    trace: dict = {}
    pipe.answer(Q, Deadline(5), trace)
    assert trace["coverage_added"] == []


def test_doc_coverage_search_failure_falls_back_without_error():
    index = FakeVectorIndex([C1], fail=True)
    retr = CoverageRetriever({Q: [_hit(C1, 1), _hit(C2, 2)]}, index)
    pipe, _, _ = _pipe((_ranked(1), "답 [1]."), cfg=_cov_cfg(), retriever=retr)
    trace: dict = {}
    res = pipe.answer(Q, Deadline(5), trace)
    assert res.status == Status.ANSWERED and trace["coverage_added"] == []


def test_doc_coverage_startup_requirements():
    retr = CoverageRetriever({}, FakeVectorIndex([C1]))
    cfg = _llm_cfg(doc_coverage={"enabled": True, "per_doc": 1})  # LLM 리랭킹 꺼짐
    with pytest.raises(ValueError, match="llm_rerank"):
        _pipe(cfg=cfg, retriever=retr)
    with pytest.raises(ValueError, match="벡터 검색기"):
        _pipe(cfg=_cov_cfg(), retriever=QueryRetriever({}))  # 벡터 검색기 없음
    with pytest.raises(ValueError, match="per_doc"):
        _pipe(cfg=_cov_cfg(per_doc=0), retriever=retr)


def test_doc_coverage_off_by_default():
    pipe, _, _ = _pipe()
    assert pipe.doc_coverage == 0 and pipe.coverage_index is None


def test_qsg_experiment_configs():
    from brag.config import load_config

    cov = load_config("configs/experiments/B_hybrid_minmax_rerank_v5_k8_llm_cov.yaml")
    v5 = load_config("configs/experiments/B_hybrid_minmax_rerank_v5_k8_llm.yaml")
    v6 = load_config("configs/experiments/B_hybrid_minmax_rerank_v6_k8_llm.yaml")
    assert cov["optimization"]["doc_coverage"] == {"enabled": True, "per_doc": 2}
    assert {k: v for k, v in cov.items() if k not in ("optimization", "name")} == {
        k: v for k, v in v5.items() if k not in ("optimization", "name")
    }
    assert v6["generation"]["prompt_version"] == "v6"
    assert v6["optimization"]["verify"]["prompt"] == "verify_v3"
    assert v6["optimization"]["doc_coverage"]["enabled"] is True


def test_doc_coverage_resolves_index_when_retriever_attached_later():
    """build_pipeline 처럼 파이프라인을 만든 뒤 검색기를 연결해도 벡터 검색기를 찾는다 (없으면 그때 실패)."""
    from test_pipeline import STORE

    from brag.pipeline import RagPipeline

    cfg = _cov_cfg()
    pipe = RagPipeline(
        cfg, retriever=None, store=STORE, llm=LLMClient(cfg, backend=FakeBackend([]))
    )
    assert pipe.coverage_index is None
    index = FakeVectorIndex([C1])
    pipe.retriever = CoverageRetriever({}, index)
    assert pipe.coverage_index is index
    with pytest.raises(ValueError, match="벡터 검색기"):
        pipe.retriever = QueryRetriever({})


def test_doc_coverage_skipped_when_rerank_would_not_run():
    """후보가 top_k_final 이하라 리랭킹을 건너뛰면 보강 청크가 검증 없이 근거로 들어가므로 보강하지 않는다."""
    qsg = _qsg_chunk()
    index = FakeVectorIndex([qsg, C1])
    retr = CoverageRetriever({Q: [_hit(C1, 1)]}, index)
    cfg = _cov_cfg()
    cfg["top_k_final"] = 2  # 후보 C1 + 보강 qsg = 2 <= 2 -> 리랭킹 없음
    pipe, _, _ = _pipe(("답 [1].",), cfg=cfg, retriever=retr, store=_cov_store(qsg))
    trace: dict = {}
    res = pipe.answer(Q, Deadline(5), trace)
    assert trace["coverage_added"] == [] and res.citations == [C1.chunk_id]


# ───────────── 인용 복구 (optimization.citation_repair, #94 ①) ─────────────
def _gen_repair(replies, *, verify=None, chunks=(C1, C2)):
    client, backend = _client(replies)
    res = generate_answer(
        Q,
        list(chunks),
        [IN_SCOPE],
        Deadline(5),
        client,
        "v4",
        verify_prompt=verify,
        repair_prompt="cite_repair_v1",
    )
    return res, backend


def test_repair_adds_missing_citation():
    """근거 번호 없는 답 → 복구 호출 1회로 번호가 붙으면 답변으로 처리한다."""
    res, backend = _gen_repair(["피크 약 920 W입니다.", "피크 약 920 W입니다 [1]."])
    assert res.status == Status.ANSWERED and res.citations == [C1.chunk_id]
    assert [c.purpose for c in res.llm_calls] == ["generate", "other"]
    assert "피크 약 920 W입니다." in backend.calls[1] and "[1] 소비 전력" in backend.calls[1]


def test_repair_fixes_out_of_range_citation():
    res, _ = _gen_repair(["920 W [7].", "920 W [2]."])
    assert res.status == Status.ANSWERED and res.citations == [C2.chunk_id]


def test_repair_not_called_for_valid_answer_or_refusal():
    res, backend = _gen_repair(["920 W [1]."])
    assert res.status == Status.ANSWERED and len(backend.calls) == 1
    res, backend = _gen_repair(["INSUFFICIENT_EVIDENCE"])
    assert res.status == Status.INSUFFICIENT_EVIDENCE and len(backend.calls) == 1


@pytest.mark.parametrize(
    "bad_fix", ["여전히 번호 없음.", "920 W [9].", "", "920 W [1] INSUFFICIENT_EVIDENCE"]
)
def test_repair_failure_keeps_original_error(bad_fix):
    """복구 답도 형식이 틀리면 원래대로 generation_error (인용 없는 주장을 내보내지 않음). 호출은 기록."""
    res, _ = _gen_repair(["920 W 입니다.", bad_fix])
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "citation"
    assert [c.purpose for c in res.llm_calls] == ["generate", "other"]


def test_repair_may_turn_into_refusal():
    res, _ = _gen_repair(["추정 3만원입니다.", "INSUFFICIENT_EVIDENCE"])
    assert res.status == Status.INSUFFICIENT_EVIDENCE


def test_repair_call_failure_keeps_original_error():
    res, _ = _gen_repair(["920 W 입니다.", RuntimeError("x")])
    assert res.status == Status.GENERATION_ERROR and len(res.llm_calls) == 2


def test_repair_runs_after_verify_when_both_bad():
    """검증 답과 초안 모두 인용이 틀려도 복구가 한 번 더 시도한다 (공식 형식 오류 유형)."""
    res, _ = _gen_repair(["920 W.", "920 W 입니다.", "920 W [1]."], verify="verify_v4")
    assert res.status == Status.ANSWERED and res.citations == [C1.chunk_id]
    assert [c.purpose for c in res.llm_calls] == ["generate", "other", "other"]


def test_repair_off_by_default_and_config():
    pipe, _, _ = _pipe()
    assert pipe.repair_prompt is None
    from brag.config import load_config

    v7 = load_config("configs/experiments/B_hybrid_minmax_rerank_v7_k8_llm.yaml")
    cr = load_config("configs/experiments/B_hybrid_minmax_rerank_v7_k8_llm_cr.yaml")
    assert cr["optimization"]["citation_repair"] == {
        "enabled": True,
        "prompt": "cite_repair_v1",
        "min_remaining_s": 8,
    }
    assert {k: v for k, v in cr["optimization"].items() if k != "citation_repair"} == {
        k: v for k, v in v7["optimization"].items() if k != "citation_repair"
    }
    assert cr["generation"] == v7["generation"] and cr["retrieval"] == v7["retrieval"]


def test_repair_skipped_when_little_time_left():
    client, backend = _client(["920 W 입니다.", "920 W [1]."])
    res = generate_answer(
        Q,
        [C1],
        [IN_SCOPE],
        Deadline(5),
        client,
        "v4",
        repair_prompt="cite_repair_v1",
        repair_min_remaining_s=100,
    )
    assert res.status == Status.GENERATION_ERROR and len(backend.calls) == 1


def test_doc_coverage_into_context_without_llm_rerank_replaces_lowest():
    """into_context: LLM 리랭킹 없이 생성 근거에 직접 넣고, 근거 수는 그대로(최하위 자리와 교체). #98 B2."""
    qsg = _qsg_chunk()
    index = FakeVectorIndex([C1, qsg, C2])  # 문서별 1위: laser_ko=C1(이미 있음), qsg_laser_ko=qsg
    retr = CoverageRetriever({Q: [_hit(C1, 1), _hit(C2, 2)]}, index)
    cfg = _llm_cfg(doc_coverage={"enabled": True, "per_doc": 1, "into_context": True})
    cfg["top_k_final"] = 2
    pipe, _, backend = _pipe(("가이드 절차 [2].",), cfg=cfg, retriever=retr, store=_cov_store(qsg))
    trace: dict = {}
    res = pipe.answer(Q, Deadline(5), trace)
    assert trace["coverage_added"] == [qsg.chunk_id]
    assert trace["context"] == [C1.chunk_id, qsg.chunk_id]  # C2 자리와 교체, 근거 2개 유지
    assert res.citations == [qsg.chunk_id] and len(backend.calls) == 1  # 리랭킹 호출 없음
    final = [h.chunk_id for h in sorted(res.retrieval[pipe.stage], key=lambda h: h.rank)]
    assert final[:2] == [C1.chunk_id, qsg.chunk_id] and final[2] == C2.chunk_id  # 생성 근거가 맨 앞
    assert trace["search_ranked"] == [C1.chunk_id, C2.chunk_id]  # 보강·재정렬 전 순수 검색 순위


@pytest.mark.parametrize(
    "into_context,fail,expected_first",
    [(True, False, C2), (True, True, C1), (False, False, C2)],
)
def test_local_rerank_coverage_matches_final_context(
    monkeypatch, into_context, fail, expected_first
):
    from brag.retrieve import cross_rerank

    class FakeLocalReranker:
        def __init__(self, model, *, candidate_k, **kwargs):
            self.candidate_k = candidate_k

        def rerank(self, question, chunks):
            if fail:
                raise RuntimeError("local ranking failed")
            return [chunks[1], chunks[2], chunks[0], chunks[3]]

    monkeypatch.setattr(cross_rerank, "CrossEncoderReranker", FakeLocalReranker)
    qsg = _qsg_chunk()
    row = C3.model_copy(update={"chunk_id": C3.chunk_id[:-4] + "0101", "chunk_type": "table_row"})
    index = FakeVectorIndex([C1, qsg, C2, C3])
    retr = CoverageRetriever({Q: [_hit(c, n) for n, c in enumerate((row, C1, C2, C3), 1)]}, index)
    cfg = _llm_cfg(
        local_rerank={"enabled": True, "model": "fixture", "candidates": 4},
        doc_coverage={"enabled": True, "per_doc": 1, "into_context": into_context},
        extra_rows={"enabled": True, "max_chunks": 1, "max_chars": 200},
    )
    cfg["top_k_final"] = 2
    pipe, _, backend = _pipe(
        ("두 번째 근거를 인용합니다 [2].",), cfg=cfg, retriever=retr, store=_cov_store(qsg, row)
    )
    trace = {}
    result = pipe.answer(Q, Deadline(5), trace)

    expected_second = qsg if into_context else C3
    expected = [expected_first.chunk_id, expected_second.chunk_id, row.chunk_id]
    assert trace["local_rerank_ok"] is not fail
    assert qsg.chunk_id in trace["candidates"]
    assert trace["coverage_added"] == ([qsg.chunk_id] if into_context else [])
    assert trace["extra_rows"] == [row.chunk_id]
    assert trace["context"] == expected
    assert [h.chunk_id for h in result.retrieval[pipe.stage]][:3] == expected
    assert result.citations == [expected_second.chunk_id] and len(backend.calls) == 1


def test_b2_config():
    from brag.config import load_config

    b = load_config("configs/experiments/B_hybrid_minmax_rerank_v7_k8_lite_rw.yaml")
    b2 = load_config("configs/experiments/B_hybrid_minmax_rerank_v8_k8_lite_rw_cov.yaml")
    assert b2["generation"]["prompt_version"] == "v8"
    assert b2["optimization"]["doc_coverage"] == {
        "enabled": True,
        "per_doc": 1,
        "into_context": True,
    }
    assert (
        not b2["optimization"]["llm_rerank"]["enabled"]
        and not b2["optimization"]["verify"]["enabled"]
    )
    assert b2["retrieval"] == b["retrieval"] and b2["top_k_final"] == b["top_k_final"] == 8


def test_v9_and_v8_only_configs():
    from brag.config import load_config

    b2 = load_config("configs/experiments/B_hybrid_minmax_rerank_v8_k8_lite_rw_cov.yaml")
    b2v9 = load_config("configs/experiments/B_hybrid_minmax_rerank_v9_k8_lite_rw_cov.yaml")
    bv8 = load_config("configs/experiments/B_hybrid_minmax_rerank_v8_k8_lite_rw.yaml")
    b = load_config("configs/experiments/B_hybrid_minmax_rerank_v7_k8_lite_rw.yaml")
    assert b2v9["generation"]["prompt_version"] == "v9"
    same = lambda a, b: {**a, "generation": b["generation"], "name": b["name"]} == b  # noqa: E731
    assert same(b2v9, b2)  # 프롬프트만 다름
    assert bv8["generation"]["prompt_version"] == "v8"
    assert same(bv8, b)  # B 에서 프롬프트만 다름 (보강 없음)
    assert not bv8["optimization"]["doc_coverage"]["enabled"]


def test_low_token_config():
    from brag.config import load_config

    c = load_config("configs/experiments/B_hybrid_minmax_rerank_v10_lowtok.yaml")
    o = c["optimization"]
    assert c["generation"]["prompt_version"] == "v10" and c["top_k_final"] == 5
    assert c["generation"]["reasoning_effort_by_purpose"] == {"rewrite": "low"}
    assert o["context_select"]["enabled"] and o["context_select"]["max_chars_by_rank"] == [
        1200,
        800,
        500,
    ]
    assert o["adaptive_k"] == {"enabled": True, "per_query": 2, "min": 2, "max": 5}
    assert o["doc_coverage"]["into_context"] and o["rewrite"]["enabled"]
    assert not o["llm_rerank"]["enabled"] and not o["verify"]["enabled"]


def test_adaptive_k_scales_with_subqueries():
    """adaptive_k: 근거 수 = 하위 검색어 수 x per_query 를 [min, max] 로 (하위 검색어 2개 -> 근거 2개 x 2)."""
    rw = {"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20}
    ak = {"enabled": True, "per_query": 1, "min": 1, "max": 3}
    cfg = _llm_cfg(rewrite=rw, adaptive_k=ak)
    cfg["top_k_final"] = 3
    retr = QueryRetriever(
        {Q: [_hit(C1, 1), _hit(C2, 2)], "용지": [_hit(C3, 1)], "전원": [_hit(C2, 1)]}
    )
    trace: dict = {}
    pipe, _, _ = _pipe(("용지\n전원", "피크 [1]."), cfg=cfg, retriever=retr)
    pipe.answer(Q, Deadline(5), trace)
    assert trace["k_final"] == 2 and len(trace["context"]) == 2
    trace2: dict = {}
    pipe2, _, _ = _pipe(("", "피크 [1]."), cfg=cfg, retriever=retr)
    pipe2.answer(Q, Deadline(5), trace2)
    assert trace2["k_final"] == 1 and len(trace2["context"]) == 1  # 하위 검색어 없음 -> min


def test_context_select_trims_each_chunk_and_keeps_ids():
    long = C1.model_copy(
        update={"text": "\n".join(["표 제목", "머리"] + [f"줄 {i}" for i in range(200)])}
    )
    cfg = _llm_cfg(context_select={"enabled": True, "max_chars": 60})
    retr = QueryRetriever({Q: [_hit(long, 1), _hit(C2, 2)]})
    pipe, _, backend = _pipe(("피크 [1].",), cfg=cfg, retriever=retr, store=ChunkStore([long, C2]))
    res = pipe.answer(Q, Deadline(5))
    assert "줄 150" not in backend.calls[0] and "표 제목" in backend.calls[0]
    assert res.citations == [long.chunk_id]


def test_into_context_keeps_only_chunk_of_another_document():
    """보강 근거는 같은 문서 근거가 2개 이상인 문서의 것부터 밀어낸다 (하나뿐인 다른 문서 근거 보존)."""
    from brag.pipeline import _replace_keeping_docs

    a1, a2 = C1, C2  # 같은 문서
    qsg = _qsg_chunk()
    extra = C3.model_copy(update={"chunk_id": "inkjet_ko:p0001:0001", "document_id": "inkjet_ko"})
    out = _replace_keeping_docs([a1, qsg, a2], [extra], 3)
    assert [c.chunk_id for c in out] == [a1.chunk_id, qsg.chunk_id, extra.chunk_id]  # a2 를 뺌
    out2 = _replace_keeping_docs([a1, qsg], [extra], 2)  # 뺄 같은 문서 근거가 없으면 최하위부터
    assert [c.chunk_id for c in out2] == [a1.chunk_id, extra.chunk_id]


def test_context_select_budget_by_rank():
    body = "\n".join(["표 제목", "머리"] + [f"줄 {i} 내용" for i in range(200)])
    c1 = C1.model_copy(update={"text": body})
    c2 = C2.model_copy(update={"text": body})
    cfg = _llm_cfg(context_select={"enabled": True, "max_chars": 40, "max_chars_by_rank": [200]})
    retr = QueryRetriever({Q: [_hit(c1, 1), _hit(c2, 2)]})
    pipe, _, backend = _pipe(("피크 [1].",), cfg=cfg, retriever=retr, store=ChunkStore([c1, c2]))
    pipe.answer(Q, Deadline(5))
    prompt = backend.calls[0]
    first, second = prompt.split("[2]")[0], prompt.split("[2]")[1]
    assert len(first) > len(second) + 100  # 1위 근거 200자, 2위 40자


def test_context_strip_prefix_removes_retrieval_only_lines():
    """색인용 맥락 줄(⟦맥락⟧ ...)은 검색에만 쓰고 생성 입력에서는 뺀다."""
    c1 = C1.model_copy(update={"text": "⟦맥락⟧ 일반 사양의 소비 전력 항목\n" + C1.text})
    cfg = _llm_cfg(context_strip_prefix="⟦맥락⟧")
    retr = QueryRetriever({Q: [_hit(c1, 1)]})
    pipe, _, backend = _pipe(("피크 [1].",), cfg=cfg, retriever=retr, store=ChunkStore([c1, C2]))
    res = pipe.answer(Q, Deadline(5))
    assert "⟦맥락⟧" not in backend.calls[0] and C1.text in backend.calls[0]
    assert res.citations == [c1.chunk_id]


def test_extra_rows_do_not_take_context_slots():
    """extra_rows: table_row 청크는 근거 자리를 차지하지 않고, 근거 뒤 보충 칸에 1개까지 붙는다."""
    row = C3.model_copy(update={"chunk_id": C3.chunk_id[:-4] + "0101", "chunk_type": "table_row"})
    cfg = _llm_cfg(extra_rows={"enabled": True, "max_chunks": 1, "max_chars": 200})
    cfg["top_k_final"] = 2
    retr = QueryRetriever({Q: [_hit(row, 1), _hit(C1, 2), _hit(C2, 3)]})
    trace: dict = {}
    pipe, _, backend = _pipe(
        ("피크 [3].",), cfg=cfg, retriever=retr, store=ChunkStore([C1, C2, row])
    )
    res = pipe.answer(Q, Deadline(5), trace)
    assert trace["context"] == [C1.chunk_id, C2.chunk_id]  # 사양 행은 근거 자리 밖
    assert trace["extra_rows"] == [row.chunk_id] and "[3]" in backend.calls[0]
    assert res.citations == [row.chunk_id]  # 보충 칸도 최종 hits 에 있어 인용 가능


def test_local_rerank_next_chunks_adds_following_subchunk(monkeypatch):
    """next_chunks: 근거에 뽑힌 조각의 같은 쪽 다음 조각을 저장소에서 가져와 근거 뒤에 붙인다."""
    from brag.retrieve import cross_rerank

    class FakeLocalReranker:
        def __init__(self, model, *, candidate_k, **kwargs):
            self.candidate_k = candidate_k

        def rerank(self, question, chunks):
            return list(chunks)

    monkeypatch.setattr(cross_rerank, "CrossEncoderReranker", FakeLocalReranker)
    nxt = C1.model_copy(update={"chunk_id": "laser_ko:p0622:0002", "text": "소비 전력 (이어짐)"})
    retr = CoverageRetriever({Q: [_hit(C1, 1), _hit(C2, 2), _hit(C3, 3)]}, FakeVectorIndex([C1]))
    cfg = _llm_cfg(
        local_rerank={"enabled": True, "model": "fixture", "candidates": 3, "next_chunks": 1}
    )
    cfg["top_k_final"] = 2
    pipe, _, _ = _pipe(("이어진 근거 [3].",), cfg=cfg, retriever=retr, store=_cov_store(nxt))
    trace: dict = {}
    res = pipe.answer(Q, Deadline(5), trace)
    assert trace["next_added"] == [nxt.chunk_id]
    assert trace["context"] == [C1.chunk_id, C2.chunk_id, nxt.chunk_id]
    assert res.citations == [nxt.chunk_id]


def test_local_rerank_new_options_reject_negative(monkeypatch):
    from brag.retrieve import cross_rerank

    monkeypatch.setattr(cross_rerank, "CrossEncoderReranker", lambda *a, **k: object())
    for key in ("next_chunks", "per_query"):
        cfg = _llm_cfg(local_rerank={"enabled": True, "model": "fixture", key: -1})
        with pytest.raises(ValueError, match=key):
            _pipe(cfg=cfg)


def test_v13_submission_config_chain():
    from brag.config import load_config
    from brag.generate.prompt import load_template

    cfg = load_config(
        "configs/experiments/B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml"
    )
    lr = cfg["optimization"]["local_rerank"]
    assert cfg["generation"]["prompt_version"] == "v13" and load_template("v13")
    assert (lr["per_query"], lr["next_chunks"]) == (3, 3)
    assert cfg["optimization"]["extra_rows"]["max_chunks"] == 8
    assert cfg["optimization"]["doc_coverage"]["into_context"] is False
    assert cfg["data"]["chunks"].endswith("chunks_sub400o3p_tf_af.jsonl")


def test_v15_lean_config_chain():
    from brag.config import load_config
    from brag.generate.prompt import load_template

    cfg = load_config(
        "configs/experiments/B_hybrid_minmax_v15_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml"
    )
    lr = cfg["optimization"]["local_rerank"]
    assert cfg["generation"]["prompt_version"] == "v15" and load_template("v15")
    assert (lr["per_query"], lr["next_chunks"]) == (1, 1)
    assert (
        cfg["optimization"]["extra_rows"]["max_chunks"],
        cfg["optimization"]["extra_rows"]["max_chars"],
    ) == (4, 200)


def test_v16_lean_config_chain():
    from brag.config import load_config
    from brag.generate.prompt import load_template

    cfg = load_config(
        "configs/experiments/B_hybrid_minmax_v16_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml"
    )
    lr = cfg["optimization"]["local_rerank"]
    tpl = load_template("v16")
    assert cfg["generation"]["prompt_version"] == "v16"
    assert "INSUFFICIENT_EVIDENCE" in tpl and "설명서에서 확인되지 않습니다" in tpl
    assert "{context}" in tpl and "{question}" in tpl and "{models}" in tpl
    assert (lr["per_query"], lr["next_chunks"]) == (1, 2)
    assert cfg["optimization"]["extra_rows"]["max_chunks"] == 4


def test_qwen_reranker_configs():
    from brag.config import load_config

    for path, llm in (
        ("configs/experiments/B_hybrid_minmax_v16_sub400o3p_tf_af_qwen4b_k5_mx_lean.yaml", False),
        ("configs/experiments/B_hybrid_minmax_v7_k8_qwen4b.yaml", False),
    ):
        cfg = load_config(path)
        lr = cfg["optimization"]["local_rerank"]
        assert lr["enabled"] and lr["model"] == "Qwen/Qwen3-Reranker-4B"
        assert (lr["device"], lr["quantize"]) == ("cuda", "int8")
        assert cfg["optimization"]["llm_rerank"]["enabled"] is llm


def test_v13_cx_config_chain():
    from brag.config import load_config
    from brag.generate.prompt import load_template

    base = load_config(
        "configs/experiments/B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml"
    )
    cx = load_config(
        "configs/experiments/B_hybrid_minmax_v13cx_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml"
    )
    d1 = load_config(
        "configs/experiments/B_hybrid_minmax_v13cx_bro_v3_d1_xrr20_k5_mx_sq3nx3_r8.yaml"
    )
    # 검색·색인·리랭커·근거 조립은 v13 r8 그대로이고, 생성 프롬프트·부분 답변 유지·근거 순서만 다르다
    assert cx["retrieval"] == base["retrieval"] and cx["data"] == base["data"]
    assert {k: v for k, v in cx["optimization"].items() if k != "context_order"} == base[
        "optimization"
    ]
    assert cx["optimization"]["context_order"] == "first_last"
    assert (
        cx["generation"]["prompt_version"] == "v13_cx" and cx["generation"]["keep_partial_answer"]
    )
    assert d1["data"]["chunks"].endswith("chunks_sub400o3p_tf_af_bro_v3_d1.jsonl")
    assert {**d1, "name": cx["name"], "data": cx["data"]} == cx
    tpl = load_template("v13_cx")
    assert load_template("v13") in tpl  # v13 규칙 전체를 그대로 포함
    assert "{context}" in tpl and "{question}" in tpl and "{models}" in tpl
    assert "INSUFFICIENT_EVIDENCE" in tpl and "[추가 답변 지침" in tpl


def test_order_first_last():
    from brag.pipeline import order_first_last

    assert order_first_last([1, 2, 3, 4, 5]) == [1, 3, 4, 5, 2]
    assert order_first_last([1, 2]) == [1, 2] and order_first_last([]) == []


def test_v16_cx_config_chain():
    from brag.config import load_config
    from brag.generate.prompt import load_template

    base = load_config(
        "configs/experiments/B_hybrid_minmax_v16_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml"
    )
    cx = load_config(
        "configs/experiments/B_hybrid_minmax_v16cx_sub400o3p_tf_af_xrr20_k5_mx_lean.yaml"
    )
    d1 = load_config("configs/experiments/B_hybrid_minmax_v16cx_bro_v3_d1_xrr20_k5_mx_lean.yaml")
    # 검색·색인·리랭커·근거 조립은 v16 lean 그대로, 프롬프트·부분 답변 유지·근거 순서만 다르다
    assert cx["retrieval"] == base["retrieval"] and cx["data"] == base["data"]
    assert {k: v for k, v in cx["optimization"].items() if k != "context_order"} == base[
        "optimization"
    ]
    assert cx["optimization"]["context_order"] == "first_last"
    assert (
        cx["generation"]["prompt_version"] == "v16_cx" and cx["generation"]["keep_partial_answer"]
    )
    assert d1["data"]["chunks"].endswith("chunks_sub400o3p_tf_af_bro_v3_d1.jsonl")
    assert {**d1, "name": cx["name"], "data": cx["data"]} == cx
    tpl = load_template("v16_cx")
    assert load_template("v16") in tpl  # v16 규칙 전체를 그대로 포함
    # 덧붙인 지침은 v13_cx 와 같은 문장
    assert (
        tpl.split("[추가 답변 지침", 1)[1] == load_template("v13_cx").split("[추가 답변 지침", 1)[1]
    )
