"""운영 안정성(Deadline 일관성·재시도·시간 초과 뒤 남은 작업·진단·BGE 협력적 취소) 무과금 시험.

가짜 클록 대신 아주 짧은 실제 시간 예산(수십~수백 ms)과 가짜 백엔드·가짜 모델을 쓴다. 외부 API·네트워크·모델 다운로드 0.
이 시험은 코드 동작(모의 시험)이며 실제 운영 응답 시간·정확도 개선의 증거가 아니다.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from brag import pipeline as pl
from brag import runtime as rt
from brag.app.server import create_app
from brag.config import load_config
from brag.generate.generator import generate_answer
from brag.generate.llm import Completion, LLMClient, LLMError
from brag.pipeline import answer_with_timeout
from brag.retrieve import vector as vector_mod
from brag.retrieve.cross_rerank import CrossEncoderReranker
from brag.runtime import Deadline, call_with_retry
from brag.schemas import Chunk, LLMCall, PipelineResult, Status

Q = "MFC-L2805DW의 피크 소비 전력은 얼마입니까?"
SECRET_ANSWER = "비밀 답변 원문"


def _cfg(**runtime):
    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["generation"] = {**cfg["generation"], "model": "fake-model"}
    cfg["pricing"] = {"as_of": "2026-11-20", "source": "test", "models": {"fake-model": {}}}
    if runtime:
        cfg["runtime"] = runtime
    return cfg


def _client(backend, **runtime) -> LLMClient:
    return LLMClient(_cfg(**runtime), backend=backend)


def _wait(cond, timeout=3.0):
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return cond()


class ScriptedBackend:
    """호출마다 (지연초, 결과|예외) 를 순서대로 수행하는 가짜 백엔드. 받은 인자를 기록한다."""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    def complete(self, **kw):
        self.calls.append(kw)
        delay, out = self.script.pop(0)
        time.sleep(delay)
        if isinstance(out, Exception):
            raise out
        return Completion(text=out, input_tokens=100, output_tokens=20, model=kw["model"])


# ───────────── P0 재시도: 남은 시간 부족 시 재시도 금지 ─────────────
def test_retry_is_blocked_when_remaining_time_is_below_threshold():
    d = Deadline(0.3)
    n = []

    def fn(rem):
        n.append(rem)
        time.sleep(0.25)
        raise ConnectionError("down")

    with pytest.raises(ConnectionError):
        call_with_retry(fn, d, max_retries=1, min_retry_remaining_s=0.2)
    assert len(n) == 1  # 남은 0.05초 < 0.2초 → 재시도 안 함


def test_retry_still_happens_when_enough_time_remains():
    d = Deadline(5)
    attempts = []

    def fn(rem):
        attempts.append(rem)
        if len(attempts) == 1:
            raise ConnectionError("blip")
        return "ok"

    assert call_with_retry(fn, d, max_retries=1) == ("ok", 1)


def test_default_retry_gate_is_three_seconds_and_configurable():
    # 기본: 남은 시간이 3초 미만이면 재시도하지 않는다(설정 runtime.retry_min_remaining_s 로 바꾼다)
    b = ScriptedBackend([(0, ConnectionError("x")), (0, "late retry")])
    with pytest.raises(LLMError):
        _client(b).complete("q", Deadline(2))
    assert len(b.calls) == 1
    b2 = ScriptedBackend([(0, ConnectionError("x")), (0, "retried")])
    text, calls = _client(b2, retry_min_remaining_s=0).complete("q", Deadline(2))
    assert text == "retried" and len(b2.calls) == 2 and [c.attempt for c in calls] == [0, 1]


def test_llm_call_timeout_never_exceeds_remaining_deadline():
    b = ScriptedBackend([(0, "ok")])
    _client(b).complete("q", Deadline(7))
    assert 0 < b.calls[0]["timeout_s"] <= 7


# ───────────── P0 임베딩: SDK 재시도·600초 기본 대기 제거, Deadline 안에서만 ─────────────
class FakeEmbeddings:
    def __init__(self, script):
        self.script, self.calls = list(script), []

    def create(self, **kw):
        self.calls.append(kw)
        out = self.script.pop(0)
        if isinstance(out, Exception):
            raise out

        class R:
            data = [type("D", (), {"embedding": [0.1, 0.2]})()]

        return R()


class FakeClient:
    def __init__(self, script):
        self.embeddings = FakeEmbeddings(script)


def test_query_embedding_call_is_bounded_by_the_request_deadline():
    c = FakeClient([None])
    embed = vector_mod.make_query_embedder(c, "m", 2)
    with rt.bind_deadline(Deadline(6)):
        assert embed("q") == [0.1, 0.2]
    assert 0 < c.embeddings.calls[0]["timeout"] <= 6


def test_query_embedding_has_a_finite_default_timeout_without_a_request_deadline():
    c = FakeClient([None])
    vector_mod.make_query_embedder(c, "m", 2)("q")
    assert c.embeddings.calls[0]["timeout"] <= vector_mod.EMBED_CALL_TIMEOUT_S


def test_query_embedding_stops_cooperatively_when_the_deadline_is_gone():
    c = FakeClient([None])
    with rt.bind_deadline(Deadline(0)):
        with pytest.raises(rt.DeadlineExceeded):
            vector_mod.make_query_embedder(c, "m", 2)("q")
    assert c.embeddings.calls == []  # 이미 한도를 넘겼으면 호출하지 않는다


def test_query_embedding_retries_connection_error_once_only_with_enough_time():
    c = FakeClient([ConnectionError("x"), None])
    with rt.bind_deadline(Deadline(10)):
        vector_mod.make_query_embedder(c, "m", 2)("q")
    assert len(c.embeddings.calls) == 2
    c2 = FakeClient([ConnectionError("x"), None])
    with rt.bind_deadline(Deadline(1.0)), pytest.raises(ConnectionError):
        vector_mod.make_query_embedder(c2, "m", 2)("q")
    assert len(c2.embeddings.calls) == 1  # 남은 시간 < 3초


def test_build_retriever_creates_openai_client_without_sdk_retries(tmp_path, monkeypatch):
    seen = {}

    class FakeOpenAI:
        def __init__(self, **kw):
            seen.update(kw)

    monkeypatch.setattr(vector_mod, "OpenAI", FakeOpenAI)
    monkeypatch.setenv("OPENAI_API_KEY", "offline-test")
    chunk = Chunk(
        chunk_id="laser_ko:p0001:0001",
        document_id="laser_ko",
        document_type="laser_manual",
        applicable_models=["MFC-L2805DW"],
        model_tag_source="section",
        title="t",
        page_start=1,
        page_end=1,
        source_url="",
        version="v",
        collected_at=datetime(2026, 11, 19),
        text="본문",
    )
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text(chunk.model_dump_json() + "\n", encoding="utf-8")
    idx = tmp_path / "idx"
    idx.mkdir()
    (idx / "b0.json").write_text(
        json.dumps({"chunk_ids": [chunk.chunk_id], "vectors": [[0.1, 0.2]]}), encoding="utf-8"
    )
    (idx / "index_meta.json").write_text(
        json.dumps(
            {
                "chunks_sha256": vector_mod.sha256_file(chunks),
                "embedding_model": "m",
                "chunk_count": 1,
                "dimension": 2,
                "batch_files": ["b0.json"],
            }
        ),
        encoding="utf-8",
    )
    cfg = {
        "data": {"chunks": str(chunks), "index_dir": str(idx)},
        "retrieval": {"vector": {"embedding_model": "m"}},
    }
    vector_mod.build_retriever(cfg)
    assert (
        seen.get("max_retries") == 0
    )  # SDK 자체 재시도(기본 2회)를 끈다 — 재시도는 Deadline 안에서 한 곳만


# ───────────── P0 Deadline 일관성·절대 기한 ─────────────
class Probe:
    """answer 가 받은 deadline 을 기록하는 가짜 파이프라인."""

    def __init__(self, work=0.0):
        self.deadline, self.bound, self.work = None, None, work

    def answer(self, question, deadline):
        self.deadline, self.bound = deadline, rt.current_deadline()
        time.sleep(self.work)
        return PipelineResult(answer="답", status=Status.ANSWERED)


def test_one_absolute_deadline_is_shared_with_the_pipeline_and_bound_as_context():
    p = Probe()
    answer_with_timeout(p, Q, 5)
    assert p.deadline is p.bound and p.deadline.seconds == 5  # 하위 모듈이 같은 객체를 읽는다


def test_deadline_counts_from_request_receipt_including_queue_time():
    p = Probe()
    answer_with_timeout(p, Q, 0.5, started_at=time.perf_counter() - 0.45)
    assert p.deadline.remaining() < 0.1  # 수신 후 0.45초 지난 뒤 시작해도 한도는 수신부터


def test_server_applies_the_response_margin_and_receipt_time(monkeypatch):
    seen = {}

    class P:
        def answer(self, q, deadline):
            seen["seconds"] = deadline.seconds
            return PipelineResult(answer="x", status=Status.INSUFFICIENT_EVIDENCE)

    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["api"] = {**cfg["api"], "server_timeout_s": 45, "response_margin_s": 2.5}
    TestClient(create_app(cfg, P(), lookup=lambda c: None, git_sha="t")).post(
        "/agent/invoke", json={"question": Q}
    )
    assert seen["seconds"] == 42.5
    cfg["api"]["response_margin_s"] = 45
    with pytest.raises(ValueError):
        create_app(cfg, P(), lookup=lambda c: None, git_sha="t")


def test_default_margin_keeps_the_existing_server_deadline():
    seen = {}

    class P:
        def answer(self, q, deadline):
            seen["seconds"] = deadline.seconds
            return PipelineResult(status=Status.INSUFFICIENT_EVIDENCE)

    cfg = load_config("configs/experiments/smoke.yaml")
    TestClient(create_app(cfg, P(), lookup=lambda c: None, git_sha="t")).post(
        "/agent/invoke", json={"question": Q}
    )
    assert seen["seconds"] == float(cfg["api"]["server_timeout_s"])


# ───────────── P0 타임아웃 뒤 남은 작업·협력적 취소 ─────────────
def test_abandoned_worker_is_counted_and_next_request_sees_it():
    release = threading.Event()

    class Blocked:
        def answer(self, q, deadline):
            release.wait(5)
            return PipelineResult(answer="late", status=Status.ANSWERED)

    d1, d2 = {}, {}
    r1, _ = answer_with_timeout(Blocked(), Q, 0.15, diag=d1)
    assert r1.status == Status.TIMEOUT and d1["timed_out"] and d1["active_after"] == 1
    answer_with_timeout(Probe(), Q, 1, diag=d2)  # 다음 요청은 남은 작업 1개를 본다
    assert d2["active_at_start"] == 1
    release.set()
    assert _wait(lambda: pl.active_workers() == 0)  # 끝나면 반환된다


def test_cooperative_check_ends_the_worker_soon_after_the_deadline():
    class Loop:
        def answer(self, q, deadline):
            while True:
                deadline.check("loop")
                time.sleep(0.01)

    d = {}
    r, _ = answer_with_timeout(Loop(), Q, 0.1, diag=d)
    assert r.status == Status.TIMEOUT
    assert _wait(lambda: pl.active_workers() == 0, 1.0)  # 협력적 취소: 남은 작업이 거의 즉시 끝난다


def test_deadline_exceeded_is_a_timeout_not_a_generic_error():
    class P:
        def answer(self, q, deadline):
            raise rt.DeadlineExceeded("x")

    r, _ = answer_with_timeout(P(), Q, 5)
    assert r.status == Status.TIMEOUT


def test_two_concurrent_requests_keep_independent_deadlines_and_finish():
    p = Probe(work=0.2)
    with ThreadPoolExecutor(2) as ex:
        diags = [{}, {}]
        futs = [ex.submit(answer_with_timeout, p, Q, 2, None, diag=d) for d in diags]
        results = [f.result() for f in futs]
    assert all(r.status == Status.ANSWERED for r, _ in results)
    assert all(d["timed_out"] is False for d in diags)
    assert _wait(lambda: pl.active_workers() == 0)


# ───────────── P0 기록: 알려진 호출·진행 중 호출·UNKNOWN 사용량 ─────────────
class TwoCalls:
    """첫 호출은 끝나고 두 번째 호출이 시간 초과 시점까지 끝나지 않는 파이프라인."""

    def __init__(self, backend):
        self.client = _client(backend)

    def answer(self, question, deadline):
        self.client.complete("1", deadline, purpose="rewrite")
        self.client.complete("2", deadline, purpose="generate")
        return PipelineResult(answer="x", status=Status.ANSWERED)


def test_default_timeout_result_has_no_calls_as_before():
    b = ScriptedBackend([(0, "r"), (0.4, "g")])
    r, _ = answer_with_timeout(TwoCalls(b), Q, 0.15)
    assert r.status == Status.TIMEOUT and r.llm_calls == []


def test_partial_calls_are_kept_and_inflight_usage_is_unknown_not_zero():
    b = ScriptedBackend([(0, "r"), (0.4, "g")])
    d = {}
    r, _ = answer_with_timeout(TwoCalls(b), Q, 0.15, diag=d, partial_calls_on_timeout=True)
    assert r.status == Status.TIMEOUT
    done = [c for c in r.llm_calls if not c.error]
    unknown = [c for c in r.llm_calls if c.error]
    assert len(done) == 1 and done[0].purpose == "rewrite" and done[0].input_tokens == 100
    assert len(unknown) == 1 and unknown[0].purpose == "generate" and unknown[0].input_tokens == 0
    assert "usage unknown" in unknown[0].error  # 0 으로 확정하지 않고 '미확정'으로 표시
    assert d["llm_inflight_at_return"] == 1 and d["llm_calls_by_purpose"] == {"rewrite": 1}


def test_failed_attempts_and_retries_are_recorded_in_diag():
    b = ScriptedBackend([(0, ConnectionError("x")), (0, "ok")])

    class P:
        client = _client(b, retry_min_remaining_s=0)

        def answer(self, q, deadline):
            self.client.complete("q", deadline)
            return PipelineResult(answer="a", status=Status.ANSWERED)

    d = {}
    answer_with_timeout(P(), Q, 5, diag=d)
    assert d["llm_retries"] == 1 and d["llm_failed_attempts"] == 1


def _events(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "brag.app"]


def _app(pipeline, **api):
    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["api"] = {**cfg["api"], **api}
    return TestClient(create_app(cfg, pipeline, lookup=lambda c: None, git_sha="t"))


def test_timeout_and_insufficient_evidence_are_distinct_in_the_internal_log(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")

    class Slow:
        def answer(self, q, deadline):
            time.sleep(0.4)
            return PipelineResult(status=Status.ANSWERED, answer="x")

    class NoEvidence:
        def answer(self, q, deadline):
            return PipelineResult(status=Status.INSUFFICIENT_EVIDENCE)

    for pipe, secs in ((Slow(), 0.15), (NoEvidence(), 5)):
        body = _app(pipe, server_timeout_s=secs).post("/agent/invoke", json={"question": Q}).json()
        assert body["abstained"] is True  # 외부 응답은 둘 다 같은 거부 형식
    inv = [e for e in _events(caplog) if e["event"] == "invoke"]
    assert [e["status"] for e in inv] == ["timeout", "insufficient_evidence"]
    assert inv[0]["usage_complete"] is False and inv[1]["usage_complete"] is True


def test_stage_diagnostics_are_logged_without_sensitive_text(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")

    class Staged:
        def answer(self, q, deadline):
            deadline.begin("rewrite")
            time.sleep(0.02)
            deadline.begin("generate")
            time.sleep(0.02)
            return PipelineResult(answer=SECRET_ANSWER, status=Status.ANSWERED)

    _app(Staged()).post("/agent/invoke", json={"question": Q, "request_id": "r-trace"})
    ev = [e for e in _events(caplog) if e["event"] == "invoke_stages"][-1]
    assert ev["request_id"] == "r-trace" and set(ev["stages_ms"]) == {"rewrite", "generate"}
    assert ev["stages_ms"]["rewrite"] >= 15 and ev["queue_ms"] >= 0 and ev["timed_out"] is False
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert Q not in text and SECRET_ANSWER not in text and "OPENAI" not in text.upper()


def test_stage_in_progress_is_reported_when_a_request_times_out(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")

    class StuckInRerank:
        def answer(self, q, deadline):
            deadline.begin("retrieval")
            deadline.begin("rerank")
            time.sleep(0.4)
            return PipelineResult(status=Status.ANSWERED, answer="x")

    _app(StuckInRerank(), server_timeout_s=0.15).post("/agent/invoke", json={"question": Q})
    ev = [e for e in _events(caplog) if e["event"] == "invoke_stages"][-1]
    assert ev["timed_out"] is True and ev["stage_in_progress"] == "rerank"


def test_stage_trace_can_be_turned_off(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    _app(Probe(), stage_trace=False).post("/agent/invoke", json={"question": Q})
    assert not [e for e in _events(caplog) if e["event"] == "invoke_stages"]


def test_partial_usage_flag_defaults_off_and_only_changes_the_reported_tokens():
    def run(**api):
        b = ScriptedBackend([(0, "r"), (0.4, "g")])
        c = _app(TwoCalls(b), server_timeout_s=0.15, **api)
        return c.post("/agent/invoke", json={"question": Q}).json()

    off, on = run(), run(report_partial_usage_on_timeout=True)
    assert off["usage"]["total_tokens"] == 0  # 기본: 기존 동작(0 보고)
    assert (
        on["usage"]["total_tokens"] == 120
    )  # 끝난 호출(rewrite)만 보고, 진행 중 호출은 알 수 없음
    assert set(off) == set(on)  # 응답 스키마는 같다


# ───────────── P0 BGE: 배치 경계에서 한도 확인, 한도 안에서는 결과 동일 ─────────────
class FakeCE:
    def __init__(self, delay=0.0):
        self.batches, self.delay = [], delay

    def predict(self, pairs, batch_size=8, show_progress_bar=False):
        self.batches.append(len(pairs))
        time.sleep(self.delay)
        return [float(len(t)) for _, t in pairs]


def _reranker(model, batch_size=2):
    r = CrossEncoderReranker.__new__(CrossEncoderReranker)  # 실제 모델을 불러오지 않는다
    r.model, r.batch_size, r.max_chars, r.search_weight, r.candidate_k = (
        model,
        batch_size,
        100,
        0.0,
        5,
    )
    return r


def _chunks(n):
    return [
        Chunk(
            chunk_id=f"laser_ko:p{i + 1:04d}:0001",
            document_id="laser_ko",
            document_type="laser_manual",
            applicable_models=["MFC-L2805DW"],
            model_tag_source="section",
            title="t",
            page_start=i + 1,
            page_end=i + 1,
            source_url="",
            version="v",
            collected_at=datetime(2026, 11, 19),
            text="x" * (i + 1),
        )
        for i in range(n)
    ]


def test_rerank_stops_between_batches_after_the_deadline():
    m = FakeCE(delay=0.06)
    with rt.bind_deadline(Deadline(0.05)), pytest.raises(rt.DeadlineExceeded):
        _reranker(m).rerank("q", _chunks(6))
    assert m.batches == [2]  # 첫 배치 뒤 한도 확인 → 나머지 배치(CPU 작업)를 하지 않는다


def test_rerank_result_is_identical_with_or_without_a_bound_deadline():
    chunks = _chunks(7)
    plain = [c.chunk_id for c in _reranker(FakeCE()).rerank("q", chunks)]
    m = FakeCE()
    with rt.bind_deadline(Deadline(30)):
        bound = [c.chunk_id for c in _reranker(m).rerank("q", chunks)]
    assert bound == plain and m.batches == [2, 2, 2, 1]


# ───────────── P1 정상 답변 보존·시간 예산 기반 추론 강도(기본 꺼짐) ─────────────
def _gen_chunks():
    return _chunks(2)


def test_valid_answer_is_not_discarded_when_citation_repair_has_no_time():
    b = ScriptedBackend([(0, "답입니다 [1].")])
    c = _client(b)
    res = generate_answer(
        Q,
        _gen_chunks(),
        ["MFC-L2805DW"],
        Deadline(5),
        c,
        "v1",
        repair_prompt="cite_repair_v1",
        repair_min_remaining_s=100,
    )
    assert (
        res.status == Status.ANSWERED and len(b.calls) == 1
    )  # 보정 불필요·불가여도 유효한 답은 그대로


def test_citation_repair_is_skipped_below_min_remaining_and_invalid_answer_is_not_promoted():
    b = ScriptedBackend([(0, "근거 없는 인용 [9].")])
    res = generate_answer(
        Q,
        _gen_chunks(),
        ["MFC-L2805DW"],
        Deadline(5),
        _client(b),
        "v1",
        repair_prompt="cite_repair_v1",
        repair_min_remaining_s=100,
    )
    assert len(b.calls) == 1  # 남은 시간 부족 → 보정 호출 없음
    assert (
        res.status == Status.GENERATION_ERROR and res.answer == ""
    )  # 잘못된 인용 답을 성공으로 위장하지 않음


def test_llmcall_model_for_unfinished_calls_never_counts_as_measured_usage():
    from brag.app.convert import build_usage

    unfinished = LLMCall(
        model="unknown", purpose="generate", error="in_flight_at_timeout: usage unknown"
    )
    u = build_usage([unfinished], ("gpt-6-luna", "text-embedding-3-small"))
    assert u.total_tokens == 0  # 합계에는 들어가지 않는다 — usage_complete=false 로만 구분


# ───────────── 공식 응답 스키마 유지 ─────────────
def test_timeout_response_keeps_the_official_schema():
    from tests.test_api import _check_format

    r = _app(Probe(work=0.4), server_timeout_s=0.15).post("/agent/invoke", json={"question": Q})
    body = _check_format(r)  # 규격 v1 형식 검사(상태 200·크기·필드)
    assert body["abstained"] is True and body["evidence"] == [] and "usage" in body


# ───────────── 복합 질문(단일 모델 + 여러 요구): Deadline·fallback·후처리가 정확성을 훼손하지 않는지 ─────────────
# 합성 질문만 쓴다(공식 문항 원문·특화 규칙 없음). 모의 시험이며 실제 정확도 증거가 아니다.
COMPOUND_Q = "MFC-L2805DW의 피크 소비 전력과 전원 연결 방법, 용지 걸림 해제 방법을 알려 주세요."
SUBQS = ["피크 소비 전력", "전원 연결", "용지 걸림 해제"]
FULL_ANSWER = "피크 약 920 W [1]. 전원 코드를 연결합니다 [2]. 걸림은 커버를 엽니다 [3]."


def _compound_pipe(replies, *, backend=None, **opt):
    from tests.test_llm_steps import C1, C2, C3, QueryRetriever, _hit, _llm_cfg
    from tests.test_pipeline import _pipe

    cfg = _llm_cfg(
        rewrite={"enabled": True, "method": "llm", "max_queries": 3, "max_hits": 20}, **opt
    )
    retr = QueryRetriever(
        {
            COMPOUND_Q: [_hit(C1, 1)],
            SUBQS[0]: [_hit(C1, 1)],
            SUBQS[1]: [_hit(C2, 1)],
            SUBQS[2]: [_hit(C3, 1)],
        }
    )
    pipe, _, be = _pipe(replies, cfg=cfg, retriever=retr)
    if backend is not None:
        pipe.llm.backend = backend
    return pipe, retr, be


def test_compound_question_keeps_full_decomposition_and_all_evidence_with_ample_time():
    pipe, retr, be = _compound_pipe(("\n".join(SUBQS), FULL_ANSWER))
    res = pipe.answer(COMPOUND_Q, Deadline(30))
    assert retr.queries == [COMPOUND_Q, *SUBQS]  # 하위 검색어가 줄지 않는다
    prompt = be.calls[1]
    assert all(f"[{i}]" in prompt for i in (1, 2, 3)) and COMPOUND_Q in prompt
    assert res.status == Status.ANSWERED and len(res.citations) == 3
    assert all(k in res.answer for k in ("920 W", "전원 코드", "커버"))  # 세 요구 모두 답에 남음


def test_runtime_knobs_do_not_change_prompt_evidence_or_answer():
    base = _compound_pipe(("\n".join(SUBQS), FULL_ANSWER))
    r0 = base[0].answer(COMPOUND_Q, Deadline(30))
    knob = _compound_pipe(("\n".join(SUBQS), FULL_ANSWER))
    knob[0].llm.retry_min_remaining_s = 0  # 설정으로 끌 수 있는 재시도 게이트
    r1, _ = answer_with_timeout(knob[0], COMPOUND_Q, 30, diag={}, partial_calls_on_timeout=True)
    assert base[2].calls == knob[2].calls  # 두 호출의 프롬프트 완전 동일
    assert (r0.answer, r0.citations) == (r1.answer, r1.citations)


def test_generation_timeout_on_compound_question_is_a_timeout_never_a_partial_answer():
    slow = ScriptedBackend([(0, "\n".join(SUBQS)), (0.5, FULL_ANSWER)])
    pipe, _, _ = _compound_pipe(("x",), backend=slow)
    d = {}
    r, _ = answer_with_timeout(pipe, COMPOUND_Q, 0.25, diag=d, partial_calls_on_timeout=True)
    assert (
        r.status == Status.TIMEOUT and r.answer == "" and r.citations == []
    )  # 일부 요구만 답한 척하지 않는다
    done = [c for c in r.llm_calls if not c.error]
    assert [c.purpose for c in done] == ["rewrite"]  # 끝난 호출만 확정 기록
    assert [c.purpose for c in r.llm_calls if c.error] == [
        "generate"
    ]  # 진행 중 생성은 사용량 미확정
    assert d["stage_in_progress"] == "generate"  # 어느 단계에서 한도를 넘겼는지


def test_compound_answer_is_kept_when_citation_repair_has_no_time():
    pipe, _, be = _compound_pipe(
        ("\n".join(SUBQS), FULL_ANSWER),
        citation_repair={"enabled": True, "prompt": "cite_repair_v1", "min_remaining_s": 100},
    )
    res = pipe.answer(COMPOUND_Q, Deadline(30))
    assert (
        res.status == Status.ANSWERED and len(be.calls) == 2
    )  # 보정 호출 없음, 유효한 복합 답은 그대로
    assert len(res.citations) == 3


def test_compound_answer_with_an_out_of_range_citation_is_not_promoted_without_repair():
    bad = "피크 약 920 W [1]. 전원 코드를 연결합니다 [9]. 걸림은 커버를 엽니다 [3]."
    pipe, _, be = _compound_pipe(
        ("\n".join(SUBQS), bad),
        citation_repair={"enabled": True, "prompt": "cite_repair_v1", "min_remaining_s": 100},
    )
    res = pipe.answer(COMPOUND_Q, Deadline(30))
    assert (
        res.status == Status.GENERATION_ERROR and res.answer == ""
    )  # 기존 엄격 정책 유지(성공으로 위장 안 함)
    assert len(be.calls) == 2


def test_citation_repair_runs_when_there_is_time_and_fixes_the_compound_answer():
    bad = "피크 약 920 W [1]. 전원 코드를 연결합니다 [9]. 걸림은 커버를 엽니다 [3]."
    pipe, _, be = _compound_pipe(
        ("\n".join(SUBQS), bad, FULL_ANSWER),
        citation_repair={"enabled": True, "prompt": "cite_repair_v1", "min_remaining_s": 1},
    )
    res = pipe.answer(COMPOUND_Q, Deadline(30))
    assert res.status == Status.ANSWERED and len(res.citations) == 3 and len(be.calls) == 3


def test_concurrent_compound_requests_do_not_mix_answers():
    class Echo:
        def answer(self, question, deadline):
            time.sleep(0.05)
            return PipelineResult(answer=f"답:{question}", status=Status.ANSWERED)

    qs = [f"{COMPOUND_Q} #{i}" for i in range(6)]
    with ThreadPoolExecutor(3) as ex:
        results = list(ex.map(lambda q: answer_with_timeout(Echo(), q, 5)[0], qs))
    assert [r.answer for r in results] == [f"답:{q}" for q in qs]  # 질문-답 짝 보존(문항 독립성)


# ───────────── Track A 보완: 배포 임베딩 경로·설정 일관성·남은 작업·기록 경쟁·인용 상태 ─────────────
def test_deployed_factory_chain_ends_in_the_bounded_embedder():
    import inspect

    import exp_day5.relation_retrieval as shell
    from brag.retrieve import hybrid, relation

    assert (
        shell.build_retriever is relation.build_retriever
    )  # 배포 설정의 팩토리는 src 구현과 같은 함수
    assert "from brag.retrieve.hybrid import build_retriever" in inspect.getsource(
        relation.build_retriever
    )
    assert (
        hybrid.build_vector_retriever is vector_mod.build_retriever
    )  # 마지막은 #148 의 임베딩 경로


def test_pipeline_puts_runtime_settings_on_the_deadline_for_submodules():
    from tests.test_pipeline import FakeRetriever, _cfg, _pipe

    seen = {}

    class Spy(FakeRetriever):
        def search(self, query, models, top_k):
            d = rt.current_deadline()
            seen.update(
                retry_min=d.retry_min_remaining_s, retries=d.max_retries, cap=d.embed_call_timeout_s
            )
            return super().search(query, models, top_k)

    cfg = _cfg()
    cfg["max_retries"] = 2
    cfg["runtime"] = {"retry_min_remaining_s": 0.5, "embed_call_timeout_s": 7}
    pipe, _, _ = _pipe(cfg=cfg, retriever=Spy())
    answer_with_timeout(pipe, Q, 10)  # 서버와 같은 경로: Deadline 이 컨텍스트에 묶인다
    assert seen == {"retry_min": 0.5, "retries": 2, "cap": 7.0}


def test_embedder_uses_the_same_retry_policy_and_cap_as_the_llm_client():
    d = Deadline(30)
    d.max_retries, d.retry_min_remaining_s, d.embed_call_timeout_s = 2, 0.5, 7.0
    c = FakeClient([ConnectionError("a"), ConnectionError("b"), None])
    with rt.bind_deadline(d):
        vector_mod.make_query_embedder(c, "m", 2)("q")
    assert len(c.embeddings.calls) == 3 and all(k["timeout"] <= 7.0 for k in c.embeddings.calls)


def test_embedding_attempts_failures_and_retries_are_recorded_without_error_text():
    d = Deadline(30)
    c = FakeClient([ConnectionError("secret-detail"), None])
    with rt.bind_deadline(d):
        vector_mod.make_query_embedder(c, "m", 2)("q")
    e = d.snapshot()["embedding"]
    assert e == {"calls": 2, "failed": 1, "retries": 1, "inflight": 0}
    assert "secret-detail" not in json.dumps(e)


def test_embedding_failure_modes_map_to_retrieval_error_or_timeout():
    from tests.test_pipeline import FakeRetriever, _pipe

    p1, _, _ = _pipe(retriever=FakeRetriever(error=ConnectionError("embedding down")))
    assert (
        p1.answer(Q, Deadline(10)).status == Status.RETRIEVAL_ERROR
    )  # 연결 오류: 검색 실패로 기록
    p2, _, _ = _pipe(retriever=FakeRetriever(error=rt.DeadlineExceeded("x")))
    r = p2.answer(Q, Deadline(10))
    assert r.status == Status.TIMEOUT and r.error_stage == "retrieve"  # 한도 초과: 시간 초과로 구분


def test_request_that_expired_in_the_queue_never_starts_the_pipeline():
    p = Probe()
    r, _ = answer_with_timeout(p, Q, 0.2, started_at=time.perf_counter() - 1.0)
    assert r.status == Status.TIMEOUT and p.deadline is None  # 파이프라인 미실행
    assert _wait(lambda: pl.active_workers() == 0)


def test_worker_cap_sheds_new_work_but_is_off_by_default():
    release = threading.Event()
    started = []

    class Blocked:
        def answer(self, q, deadline):
            started.append(q)
            release.wait(5)
            return PipelineResult(answer="x", status=Status.ANSWERED)

    answer_with_timeout(Blocked(), "first", 0.1)  # 시간 초과 → 작업 1개가 남는다
    assert pl.active_workers() == 1
    d = {}
    r, _ = answer_with_timeout(Blocked(), "second", 1, diag=d, max_active_workers=1)
    assert r.status == Status.TIMEOUT and r.error_stage == "overload" and d["shed"] is True
    assert started == ["first"]  # 두 번째는 시작도 하지 않음
    r3, _ = answer_with_timeout(Probe(), Q, 1)  # 기본(0)은 차단하지 않는다
    assert r3.status == Status.ANSWERED
    release.set()
    assert _wait(lambda: pl.active_workers() == 0)


def test_server_worker_cap_is_wired(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    release = threading.Event()

    class Blocked:
        def answer(self, q, deadline):
            release.wait(5)
            return PipelineResult(answer="x", status=Status.ANSWERED)

    c = _app(Blocked(), server_timeout_s=0.1, max_active_workers=1)
    c.post("/agent/invoke", json={"question": Q})  # 시간 초과 → 남은 작업 1개
    t = time.perf_counter()
    body = c.post("/agent/invoke", json={"question": Q}).json()
    assert body["abstained"] is True and time.perf_counter() - t < 0.09  # 두 번째는 즉시 거부
    release.set()
    assert _wait(lambda: pl.active_workers() == 0)


def test_finished_call_is_never_invisible_between_completion_and_recording():
    """끝난 호출은 기록되기 전까지 '진행 중'으로 보여야 한다 — 그 사이 snapshot 에서 호출이 사라지면 사용량이 누락된다."""
    d = Deadline(10)
    snaps = []

    class Snoop:
        text, input_tokens, model = "ok", 10, "fake-model"

        @property
        def output_tokens(self):  # LLMCall 을 만들 때(= 완료 후·기록 전) 읽힌다
            snaps.append(d.snapshot())
            return 5

    class B:
        def complete(self, **kw):
            return Snoop()

    _client(B()).complete("q", d)
    s = snaps[0]
    assert (
        len(s["inflight"]) + len(s["calls"]) == 1
    )  # 진행 중이거나 기록됐거나 — 둘 다 아닌 틈이 없다
    after = d.snapshot()
    assert len(after["calls"]) == 1 and after["inflight"] == []


def test_failed_attempt_logging_has_no_error_text_and_counts_failures(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    b = ScriptedBackend([(0, ConnectionError("secret-detail"))])

    class P:
        client = _client(b, retry_min_remaining_s=0)

        def answer(self, q, deadline):
            self.client.complete("q", deadline)
            return PipelineResult(answer="x", status=Status.ANSWERED)

    _app(P(), max_retries=0).post("/agent/invoke", json={"question": Q})
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "secret-detail" not in text and Q not in text  # 오류 문구·질문은 로그에 없다
    ev = [e for e in _events(caplog) if e["event"] == "invoke_stages"][-1]
    assert ev["llm_failed_attempts"] >= 1 and "embedding_calls" in ev


def test_diag_reports_embedding_counts_and_inflight_at_return():
    class Embeds:
        def answer(self, q, deadline):
            deadline.embed_begin()
            deadline.embed_end(0, ok=True)
            deadline.embed_begin()  # 끝나지 않은 임베딩 1개
            time.sleep(0.3)
            return PipelineResult(status=Status.ANSWERED, answer="x")

    d = {}
    answer_with_timeout(Embeds(), Q, 0.1, diag=d)
    assert d["embedding_calls"] == 1 and d["embedding_inflight_at_return"] == 1 and d["timed_out"]


# ───────────── A6 인용 상태 구분(현재 정책의 특성화, 정책은 바꾸지 않음) ─────────────
def _cite_gen(reply, *, repair_min=100):
    b = ScriptedBackend([(0, reply)])
    return generate_answer(
        Q,
        _chunks(3),
        ["MFC-L2805DW"],
        Deadline(5),
        _client(b),
        "v1",
        repair_prompt="cite_repair_v1",
        repair_min_remaining_s=repair_min,
    )


def test_citation_states_all_valid_partial_invalid_and_no_repair_time():
    ok = _cite_gen("가 [1]. 나 [2].")
    assert ok.status == Status.ANSWERED
    partial = _cite_gen("가 [1]. 나 [9].")  # 일부만 잘못됨 + 보정 시간 없음
    assert partial.status == Status.GENERATION_ERROR and partial.answer == ""
    assert (
        "유효 인용 1개 / 전체 인용 2개" in partial.error_message
    )  # 운영에서 '부분 유효' 유실 빈도를 셀 수 있다
    none = _cite_gen("근거 없는 주장")  # 인용 자체가 없음
    assert none.status == Status.GENERATION_ERROR
    refuse = _cite_gen("INSUFFICIENT_EVIDENCE")
    assert refuse.status == Status.INSUFFICIENT_EVIDENCE  # 근거 없음은 정상 거부로 구분
