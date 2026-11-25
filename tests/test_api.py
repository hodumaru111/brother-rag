"""Runner API 규격 v1 형식 + v2 usage·회귀 테스트 (docs/API.md). 공개·자체 테스트 데이터만 쓴다."""

from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from brag.app.contract import MAX_EVIDENCE, MAX_RESPONSE_BYTES, MAX_RETRIEVED_CHUNK_IDS
from brag.app.convert import to_internal_chunk_id, to_response_chunk_id
from brag.app.runner_archive import ArchiveCapacityExceeded, RunnerArchive
from brag.app.server import create_app
from brag.config import load_config
from brag.runtime import Deadline
from brag.schemas import Chunk, LLMCall, PipelineResult, RetrievalHit, Stage, Status

# 응답 문서 ID 는 설정(api.document_ids)에서 읽는다: 새 PDF 를 추가해도 테스트를 고치지 않게 (make add-doc)
ALLOWED_DOC_IDS = set(load_config("configs/base.yaml")["api"]["document_ids"].values())
OFFICIAL_LLM, OFFICIAL_EMBEDDING = "gpt-6-luna", "text-embedding-3-small"  # 운영 공지 11/22
Q = "MFC-L2805DW의 피크 소비 전력은 얼마입니까?"


def _cfg(**api_over):
    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["api"] = {**cfg["api"], **api_over}
    return cfg


def _hit(chunk_id: str, rank: int) -> RetrievalHit:
    doc, rest = chunk_id.split(":", 1)
    page = int(rest.split(":")[0][1:])
    return RetrievalHit(
        chunk_id=chunk_id,
        rank=rank,
        score=1.0 / rank,
        document_id=doc,
        page_start=page,
        page_end=page,
        applicable_models=["MFC-L2805DW"],
    )


class FixedPipeline:
    """정해진 결과를 돌려주는 가짜 파이프라인."""

    def __init__(self, result: PipelineResult | None = None, exc: Exception | None = None):
        self.result, self.exc = result, exc

    def answer(self, question: str, deadline: Deadline) -> PipelineResult:
        if self.exc:
            raise self.exc
        return self.result.model_copy(deep=True)


class SlowPipeline:
    def answer(self, question: str, deadline: Deadline) -> PipelineResult:
        time.sleep(2)
        return PipelineResult(answer="늦은 답", status=Status.ANSWERED)


class EchoPipeline:
    """질문에 따라 결정되는 결과 (문항 독립성 확인용)."""

    def answer(self, question: str, deadline: Deadline) -> PipelineResult:
        return PipelineResult(answer=f"답:{len(question)}", status=Status.ANSWERED)


def _chunk(chunk_id: str, models=("MFC-L2805DW",), title="소비 전력", section="사양") -> Chunk:
    doc, rest = chunk_id.split(":", 1)
    page = int(rest.split(":")[0][1:])
    doc_type = {"laser_ko": "laser_manual", "inkjet_ko": "inkjet_manual"}.get(doc, "faq")
    return Chunk(
        chunk_id=chunk_id,
        document_id=doc,
        document_type=doc_type,
        applicable_models=list(models),
        model_tag_source="section",
        title=title,
        section=section,
        page_start=page,
        page_end=page,
        source_url="",
        version="KOR 버전 0",
        collected_at=datetime(2026, 11, 19),
        text="청크 본문은 응답에 나오면 안 됨",
    )


# 자체 테스트용 가짜 ChunkStore. laser_ko:p0622:0002 는 일부러 최종 hits 에 넣지 않는다.
STORE = {
    c.chunk_id: c
    for c in [
        _chunk("laser_ko:p0622:0001"),
        _chunk("laser_ko:p0622:0002"),
        _chunk("laser_ko:p0621:0003", title="전원", section=None),
        _chunk("laser_ko:p0001:0001"),  # vector 단계에만 있음 (최종 단계 아님)
        _chunk("laser_ko:p0300:0001", models=("DCP-L2640DW",)),  # 다른 모델 청크
        _chunk("faq_x:p0001:0001"),  # 문서 ID 대응표에 없는 문서
    ]
}


def _answered(citations=None, rerank_extra=()) -> PipelineResult:
    rerank = [_hit("laser_ko:p0622:0001", 1), _hit("laser_ko:p0621:0003", 2)]
    rerank += [_hit(cid, 3 + i) for i, cid in enumerate(rerank_extra)]
    rerank += [_hit(f"laser_ko:p{100 + i:04d}:0001", 10 + i) for i in range(30)]
    return PipelineResult(
        answer="MFC-L2805DW의 피크 소비 전력은 약 920 W입니다.",
        status=Status.ANSWERED,
        detected_models=["MFC-L2805DW"],
        citations=citations
        if citations is not None
        else ["laser_ko:p0622:0001", "laser_ko:p0622:0002", "laser_ko:p0621:0003"],
        retrieval={Stage.VECTOR: [_hit("laser_ko:p0001:0001", 1)], Stage.RERANK: rerank},
    )


def _client(pipeline, sha="abc1234", lookup=STORE.get, **api_over) -> TestClient:
    return TestClient(create_app(_cfg(**api_over), pipeline, lookup=lookup, git_sha=sha))


def _events(caplog) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "brag.app"]


def _check_format(r) -> dict:
    """규격 v1 형식 오류 조건을 모두 검사."""
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/json")
    assert len(r.content) <= MAX_RESPONSE_BYTES
    body = r.json()
    assert isinstance(body["answer"], str) and body["answer"].strip()
    assert isinstance(body["evidence"], list) and len(body["evidence"]) <= MAX_EVIDENCE
    for ev in body["evidence"]:
        assert isinstance(ev["document_id"], str) and ev["document_id"] in ALLOWED_DOC_IDS
        assert ev["pdf_page"] is None or isinstance(ev["pdf_page"], int)
    assert isinstance(body["abstained"], bool)
    assert len(body["retrieved_chunk_ids"]) <= MAX_RETRIEVED_CHUNK_IDS
    # v2 usage (11/24 09:00 부터 Preflight 필수): 모든 응답에 있고 형식이 맞아야 한다
    u = body["usage"]
    assert set(u) == {
        "model",
        "input_tokens",
        "output_tokens",
        "total_tokens",
        "embedding_model",
        "cache_hit",  # Day-2 필수 (boolean)
    }
    assert (u["model"], u["embedding_model"]) == (OFFICIAL_LLM, OFFICIAL_EMBEDDING)
    assert isinstance(u["cache_hit"], bool)
    for k in ("input_tokens", "output_tokens", "total_tokens"):
        assert isinstance(u[k], int) and u[k] >= 0
    assert u["total_tokens"] == u["input_tokens"] + u["output_tokens"]
    return body


# ───────────── /health ─────────────
@pytest.mark.parametrize("status", [Status.ANSWERED, Status.TIMEOUT])
def test_runner_archive_keeps_the_sent_response_in_a_private_file(tmp_path, caplog, status):
    tmp_path.chmod(0o700)
    archive = RunnerArchive(tmp_path)
    sample = PipelineResult(answer="공개 테스트 답변", status=status)
    app = create_app(_cfg(), FixedPipeline(sample), runner_archive=archive)
    client = TestClient(app)
    caplog.set_level(logging.INFO, logger="brag.app")
    question = "보관 기능 확인용 공개 테스트 문항\n두 번째 줄"
    for request_id in ("pf-test", "codex-test", "r-local-check-2", None, "r-" + "a" * 63):
        client.post("/agent/invoke", json={"question": question, "request_id": request_id})
    assert list(tmp_path.iterdir()) == []
    response = client.post(
        "/agent/invoke",
        headers={"Authorization": "Bearer fake-test-value"},
        json={"question": question, "request_id": "r-test", "ignored": "fake-extra-value"},
    )
    (path,) = tmp_path.glob("*.jsonl")
    (line,) = path.read_text("utf-8").splitlines()
    record = json.loads(line)
    assert record == {
        "request_id": "r-test",
        "timestamp_kst": record["timestamp_kst"],
        "question": question,
        "response": _check_format(response),
    }
    assert path.stem == record["timestamp_kst"][:10]
    assert record["timestamp_kst"].endswith("+09:00")
    assert record["response"]["abstained"] == (status == Status.TIMEOUT)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert question not in caplog.text
    assert "공개 테스트 답변" not in caplog.text
    assert "fake-test-value" not in line
    assert "fake-extra-value" not in line


def test_runner_archive_error_preserves_the_server_response(tmp_path, caplog, monkeypatch):
    tmp_path.chmod(0o700)
    archive = RunnerArchive(tmp_path)

    def failing_write(*args):
        raise OSError("fixture content should not enter the journal")

    monkeypatch.setattr(archive, "append", failing_write)
    app = create_app(_cfg(), FixedPipeline(_answered()), runner_archive=archive)
    caplog.set_level(logging.INFO, logger="brag.app")
    response = TestClient(app).post("/agent/invoke", json={"question": Q, "request_id": "r-test"})
    assert _check_format(response)["abstained"] is False
    assert _events(caplog)[-1] == {
        "event": "runner_archive_error",
        "request_id": "r-test",
        "error": "OSError",
    }
    assert "fixture content" not in caplog.text


def test_runner_archive_budget_under_concurrent_writes_and_across_days(tmp_path):
    tmp_path.chmod(0o700)
    day = datetime(2026, 11, 25, tzinfo=UTC)
    body = b'{"answer":"public test answer"}'
    question = "Public test question"
    RunnerArchive(tmp_path).append(day, "r-one", question, body)
    first_day = tmp_path / "2026-11-25.jsonl"
    line_size = first_day.stat().st_size
    archive = RunnerArchive(tmp_path, max_bytes=2 * line_size)
    next_day = day + timedelta(days=1)

    def try_append(request_id):
        try:
            archive.append(next_day, request_id, question, body)
        except ArchiveCapacityExceeded:
            return False
        return True

    with ThreadPoolExecutor(max_workers=4) as workers:
        accepted = list(workers.map(try_append, ("r-two", "r-003", "r-004", "r-005")))
    assert sum(accepted) == 1
    assert first_day.stat().st_size == line_size
    lines = (tmp_path / "2026-11-26.jsonl").read_text("utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["response"] == json.loads(body)


def test_health():
    r = _client(FixedPipeline(_answered())).get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["git_sha"] == "abc1234"


def test_no_docs_endpoints():
    c = _client(FixedPipeline(_answered()))
    assert c.get("/docs").status_code == 404
    assert c.get("/openapi.json").status_code == 404


# ───────────── 정상 응답 ─────────────
def test_answered_mapping(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    r = _client(FixedPipeline(_answered())).post(
        "/agent/invoke", json={"question": Q, "request_id": "r-1"}
    )
    body = _check_format(r)
    assert body["abstained"] is False
    # 최종 hits 에 없는 p0622:0002 는 빠지고, 문서 ID 는 공식 ID, pdf_page 는 page_start 그대로
    assert [(e["document_id"], e["pdf_page"]) for e in body["evidence"]] == [
        ("MAN-LASER-CVL2508", 622),
        ("MAN-LASER-CVL2508", 621),
    ]
    assert _events(caplog)[-1]["n_citations_dropped"] == 1
    # 최종 단계(rerank) 순위대로, 최대 20개, 규격 표기
    ids = body["retrieved_chunk_ids"]
    assert ids[:2] == ["MAN-LASER-CVL2508#p622#01", "MAN-LASER-CVL2508#p621#03"]
    assert len(ids) == MAX_RETRIEVED_CHUNK_IDS


def test_evidence_fields_from_chunk_store():
    r = _client(FixedPipeline(_answered())).post("/agent/invoke", json={"question": Q})
    body = _check_format(r)
    assert body["evidence"][0] == {
        "document_id": "MAN-LASER-CVL2508",
        "pdf_page": 622,
        "title": "소비 전력",
        "section": "사양",
        "url": None,
    }
    assert "청크 본문" not in r.text


# ───────────── 근거 검증: 최종 hits · ChunkStore · 질문 모델 ─────────────
def _evidence_for(citations, rerank_extra=(), lookup=STORE.get) -> list:
    res = _answered(citations=citations, rerank_extra=rerank_extra)
    r = _client(FixedPipeline(res), lookup=lookup).post("/agent/invoke", json={"question": Q})
    return _check_format(r)["evidence"]


def test_citation_not_in_final_hits_excluded():
    # vector 단계에만 있고 최종(rerank) 단계에 없는 청크, 검색되지 않은 청크
    assert _evidence_for(["laser_ko:p0001:0001", "laser_ko:p0622:0002"]) == []


def test_citation_not_in_chunk_store_excluded():
    # 최종 hits 에는 있지만 ChunkStore 에 없는 청크 → ID 에서 페이지를 추측하지 않음
    assert _evidence_for(["laser_ko:p0100:0001"]) == []


def test_citation_other_model_excluded():
    # 질문 모델(MFC-L2805DW)에 적용되지 않는 청크는 최종 hits 에 있어도 제외
    ev = _evidence_for(["laser_ko:p0300:0001"], rerank_extra=["laser_ko:p0300:0001"])
    assert ev == []


def test_unknown_document_dropped():
    ev = _evidence_for(["faq_x:p0001:0001"], rerank_extra=["faq_x:p0001:0001"])
    assert ev == []


def test_no_chunk_store_means_no_evidence():
    # ChunkStore 미연결(현재 DummyPipeline 단계)에서는 근거를 만들지 않는다
    assert _evidence_for(["laser_ko:p0622:0001"], lookup=None) == []


# ───────────── evidence 보강 (api.evidence_fill) ─────────────
def _evidence_fill(citations, rerank_extra=(), **over) -> list:
    res = _answered(citations=citations, rerank_extra=rerank_extra)
    c = _client(FixedPipeline(res), evidence_fill=True, **over)
    return [
        (e["document_id"], e["pdf_page"])
        for e in _check_format(c.post("/agent/invoke", json={"question": Q}))["evidence"]
    ]


def test_evidence_fill_off_by_default():
    # 기본값: 인용한 것만 (기존 동작 그대로)
    assert _evidence_for(["laser_ko:p0621:0003"]) == [
        {
            "document_id": "MAN-LASER-CVL2508",
            "pdf_page": 621,
            "title": "전원",
            "section": None,
            "url": None,
        }
    ]


def test_evidence_fill_puts_citations_first_then_final_hits():
    # 인용(p621)이 먼저, 이어서 최종 hits 순위대로(p622). ChunkStore 에 없는 hits(p100~)는 건너뜀
    assert _evidence_fill(["laser_ko:p0621:0003"]) == [
        ("MAN-LASER-CVL2508", 621),
        ("MAN-LASER-CVL2508", 622),
    ]


def test_evidence_fill_keeps_model_and_store_checks():
    # 다른 모델 청크(p300)·대응표 밖 문서(faq_x)는 최종 hits 에 있어도 채우지 않는다
    got = _evidence_fill(
        ["laser_ko:p0622:0001"], rerank_extra=["laser_ko:p0300:0001", "faq_x:p0001:0001"]
    )
    assert got == [("MAN-LASER-CVL2508", 622), ("MAN-LASER-CVL2508", 621)]


def test_evidence_fill_dedupes_pages_and_caps_at_five():
    # 같은 쪽(p622 의 두 청크)은 한 번만. 채워도 최대 5개
    extra = [f"laser_ko:p{500 + i:04d}:0001" for i in range(8)]
    store = {**STORE, **{cid: _chunk(cid) for cid in extra}}
    got = _evidence_fill(
        ["laser_ko:p0622:0001", "laser_ko:p0622:0002"], rerank_extra=extra, lookup=store.get
    )
    assert len(got) == MAX_EVIDENCE and len(set(got)) == MAX_EVIDENCE
    assert got[:2] == [("MAN-LASER-CVL2508", 622), ("MAN-LASER-CVL2508", 621)]


def test_evidence_fill_not_applied_to_abstain():
    res = PipelineResult(
        status=Status.INSUFFICIENT_EVIDENCE,
        retrieval={Stage.RERANK: [_hit("laser_ko:p0622:0001", 1)]},
    )
    body = _check_format(
        _client(FixedPipeline(res), evidence_fill=True).post("/agent/invoke", json={"question": Q})
    )
    assert body["abstained"] is True and body["evidence"] == []


def test_evidence_fill_experiment_config():
    from brag.config import load_config

    cfg = load_config("configs/experiments/B_hybrid_minmax_rerank_evfill.yaml")
    base = load_config("configs/experiments/B_hybrid_minmax_rerank.yaml")
    assert cfg["api"]["evidence_fill"] is True and base["api"]["evidence_fill"] is False
    assert cfg["retrieval"] == base["retrieval"] and cfg["generation"] == base["generation"]


# ───────────── 거부·오류·타임아웃: 항상 200 + 거부 형식 ─────────────
def test_insufficient_keeps_retrieved_ids():
    res = PipelineResult(
        status=Status.INSUFFICIENT_EVIDENCE,
        retrieval={Stage.HYBRID: [_hit("inkjet_ko:p0010:0002", 1)]},
    )
    body = _check_format(_client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q}))
    assert body["abstained"] is True and body["evidence"] == []
    assert body["retrieved_chunk_ids"] == ["MAN-INKJET-CVT830#p10#02"]


@pytest.mark.parametrize(
    "status", [Status.RETRIEVAL_ERROR, Status.GENERATION_ERROR, Status.TIMEOUT]
)
def test_error_statuses_abstain(status):
    res = PipelineResult(status=status, error_stage="x", error_message="secret detail")
    r = _client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q})
    body = _check_format(r)
    assert body["abstained"] is True and body["evidence"] == []
    assert "secret detail" not in r.text


def test_pipeline_exception_is_200_and_internal_status_logged(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    r = _client(FixedPipeline(exc=RuntimeError("boom"))).post(
        "/agent/invoke", json={"question": Q, "request_id": "r-err"}
    )
    body = _check_format(r)
    assert body["abstained"] is True
    events = _events(caplog)
    # 응답은 거부 형식이지만 내부 status 는 정상 거부로 바뀌지 않는다
    assert events[-1]["status"] == "generation_error"
    assert events[-1]["request_id"] == "r-err"
    assert events[-1]["usage_complete"] is False  # 파이프라인 예외로 호출 기록을 잃음
    # 로그에 질문 원문을 남기지 않는다
    assert all(Q not in rec.getMessage() for rec in caplog.records)


def test_not_implemented_pipeline_is_retrieval_error(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    r = _client(FixedPipeline(exc=NotImplementedError("todo"))).post(
        "/agent/invoke", json={"question": Q}
    )
    _check_format(r)
    assert _events(caplog)[-1]["status"] == "retrieval_error"


def test_api_log_is_safe_record(caplog, tmp_path, monkeypatch):
    """API 경로의 실행 기록: RunRecord·파일을 만들지 않고, 로그 한 줄에 안전한 필드만 남긴다."""
    caplog.set_level(logging.INFO, logger="brag.app")
    res = _answered()
    client = _client(FixedPipeline(res))  # 설정은 저장소에서 읽고, 호출은 빈 폴더에서
    monkeypatch.chdir(tmp_path)
    client.post("/agent/invoke", json={"question": Q, "request_id": "r-log"})
    ev = _events(caplog)[-1]
    assert set(ev) == {
        "event",
        "request_id",
        "status",
        "error_stage",
        "latency_ms",
        "abstained",
        "n_evidence",
        "n_citations_dropped",
        "n_retrieved",
        "n_llm_calls",
        "total_tokens",
        "usage_complete",
    }
    assert ev["status"] == "answered" and ev["request_id"] == "r-log"
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert Q not in text and res.answer not in text and "청크 본문" not in text
    assert list(tmp_path.iterdir()) == []  # runs/ 등 기록 파일을 만들지 않음


def test_timeout_returns_within_limit(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    c = _client(SlowPipeline(), server_timeout_s=0.3)
    t0 = time.perf_counter()
    body = _check_format(c.post("/agent/invoke", json={"question": Q}))
    assert time.perf_counter() - t0 < 1.5
    assert body["abstained"] is True
    # 응답은 거부 형식이지만 내부 기록은 timeout (정상 거부로 세지 않음)
    assert _events(caplog)[-1]["status"] == "timeout"
    # 끊긴 호출의 토큰은 셀 수 없음 -> 응답 0 은 '실측 0' 이 아니라는 표시
    assert _events(caplog)[-1]["usage_complete"] is False


# ───────────── 요청 형식 ─────────────
def test_extra_fields_ignored():
    body = _check_format(
        _client(FixedPipeline(_answered())).post(
            "/agent/invoke", json={"question": Q, "request_id": "r", "qid": "x", "model_code": "y"}
        )
    )
    assert body["abstained"] is False


@pytest.mark.parametrize(
    "payload",
    [b"not json", b"{}", b'{"question": ""}', b'{"question": 3}', b"[]", b""],
)
def test_bad_request_body_is_200(payload):
    r = _client(FixedPipeline(_answered())).post(
        "/agent/invoke", content=payload, headers={"content-type": "application/json"}
    )
    body = _check_format(r)
    assert body["abstained"] is True


def test_no_redirect_on_trailing_slash():
    r = _client(FixedPipeline(_answered())).post(
        "/agent/invoke/", json={"question": Q}, follow_redirects=False
    )
    assert r.status_code not in (301, 302, 307, 308)


# ───────────── 크기·독립성 ─────────────
def test_response_size_capped():
    res = PipelineResult(answer="가" * 100_000, status=Status.ANSWERED)
    r = _client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q})
    body = _check_format(r)
    assert body["answer"].startswith("가")


def test_requests_are_independent():
    c = _client(EchoPipeline())
    c.post("/agent/invoke", json={"question": "앞 질문입니다"})
    after = c.post("/agent/invoke", json={"question": Q}).json()
    alone = _client(EchoPipeline()).post("/agent/invoke", json={"question": Q}).json()
    assert after == alone


def test_dummy_pipeline_from_config():
    """smoke 설정(dummy 파이프라인)으로 서버 전체가 뜨고 형식대로 응답한다."""
    c = TestClient(create_app(_cfg(), git_sha="test"))
    assert c.get("/health").json()["status"] == "ok"
    _check_format(c.post("/agent/invoke", json={"question": Q}))


# ───────────── ID 변환 ─────────────
def test_chunk_id_round_trip():
    doc_map = _cfg()["api"]["document_ids"]
    for internal in ["laser_ko:p0622:0001", "inkjet_ko:p0010:0012", "laser_ko:p0633:0105"]:
        rid = to_response_chunk_id(internal, doc_map)
        assert rid is not None and rid.split("#")[0] in ALLOWED_DOC_IDS
        assert to_internal_chunk_id(rid, doc_map) == internal
    assert to_response_chunk_id("laser_ko:p0622:0001", doc_map) == "MAN-LASER-CVL2508#p622#01"
    # Day-2 QSG: 응답 ID 는 파일명에서 .pdf 를 뺀 값, 페이지는 PDF 1부터
    assert set(doc_map.values()) == ALLOWED_DOC_IDS
    for internal, rid in [
        ("qsg_inkjet_ko:p0004:0001", "QSG-INKJET-CVT830#p4#01"),
        ("qsg_laser_ko:p0002:0001", "QSG-LASER-CVL2480#p2#01"),
    ]:
        assert to_response_chunk_id(internal, doc_map) == rid
        assert to_internal_chunk_id(rid, doc_map) == internal
    assert to_response_chunk_id("unknown:p0001:0001", doc_map) is None


# ───────────── v2 usage ─────────────
def _call(i, o, **kw) -> LLMCall:
    fields = {"model": "gpt-6-luna-2026-11-01", "purpose": "generate", **kw}
    return LLMCall(input_tokens=i, output_tokens=o, **fields)


def test_usage_sums_measured_tokens_including_retry():
    res = _answered()
    res.llm_calls = [
        _call(0, 0, attempt=0, error="APIConnectionError: reset"),  # 실패한 시도 (토큰 0)
        _call(1200, 250, attempt=1),
        _call(30, 5, purpose="rewrite"),  # 추가 LLM 호출도 합산
    ]
    body = _check_format(_client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q}))
    assert body["usage"] == {
        "model": OFFICIAL_LLM,  # API 가 돌려준 세부 모델명이 아니라 설정 모델명
        "input_tokens": 1230,
        "output_tokens": 255,
        "total_tokens": 1485,
        "embedding_model": OFFICIAL_EMBEDDING,
        "cache_hit": False,
    }


def test_usage_excludes_estimated_and_cached_tokens():
    """공지: 토큰은 실제 API 가 반환한 값만. 가짜 백엔드 추정치·캐시 적중은 넣지 않는다."""
    res = _answered()
    res.llm_calls = [
        _call(500, 50, token_source="estimated"),
        _call(0, 0, cached=True),
        _call(10, 2),
    ]
    body = _check_format(_client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q}))
    assert (body["usage"]["input_tokens"], body["usage"]["output_tokens"]) == (10, 2)
    assert body["usage"]["cache_hit"] is False  # 실제 호출이 섞였으면 캐시 답변이 아니다


def test_cache_hit_only_when_every_call_was_cached():
    res = _answered()
    res.llm_calls = [_call(0, 0, cached=True)]
    body = _check_format(_client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q}))
    assert body["usage"]["cache_hit"] is True
    assert body["usage"]["total_tokens"] == 0
    # LLM 을 부르지 않은 거부는 캐시 답변이 아니다
    refusal = PipelineResult(status=Status.INSUFFICIENT_EVIDENCE, error_stage="out_of_scope")
    body = _check_format(
        _client(FixedPipeline(refusal)).post("/agent/invoke", json={"question": Q})
    )
    assert body["usage"]["cache_hit"] is False


@pytest.mark.parametrize("payload", [b"not json", b"{}"])
def test_usage_present_on_bad_request(payload):
    r = _client(FixedPipeline(_answered())).post("/agent/invoke", content=payload)
    assert _check_format(r)["usage"]["total_tokens"] == 0


def test_usage_present_on_server_error_and_refusal():
    c = _client(FixedPipeline(exc=RuntimeError("boom")))
    assert (
        _check_format(c.post("/agent/invoke", json={"question": Q}))["usage"]["total_tokens"] == 0
    )
    refusal = PipelineResult(status=Status.INSUFFICIENT_EVIDENCE, error_stage="out_of_scope")
    c = _client(FixedPipeline(refusal))
    assert (
        _check_format(c.post("/agent/invoke", json={"question": Q}))["usage"]["total_tokens"] == 0
    )


def test_base_config_reports_official_models():
    """Preflight 는 보고된 모델이 공식 모델과 다르면 FAIL (11/23 09:00~)."""
    from brag.app.convert import reported_models

    assert reported_models(load_config("configs/base.yaml")) == (OFFICIAL_LLM, OFFICIAL_EMBEDDING)


def test_missing_embedding_config_is_clear_error():
    from brag.app.convert import reported_models

    cfg = _cfg()
    cfg["retrieval"] = {"stages": ["bm25"]}
    with pytest.raises(ValueError, match="embedding_model"):
        reported_models(cfg)


def test_response_without_usage_is_never_sent(monkeypatch):
    """usage 를 빠뜨린 경로가 생겨도 null 로 나가지 않고, usage 를 채운 거부 응답으로 바뀐다."""
    import brag.app.server as server_mod

    real = server_mod.build_usage
    seen = []

    def first_call_missing(calls, models):  # 정상 경로에서 usage 를 빠뜨린 상황을 흉내
        seen.append(1)
        return None if len(seen) == 1 else real(calls, models)

    monkeypatch.setattr(server_mod, "build_usage", first_call_missing)
    body = _check_format(
        _client(FixedPipeline(_answered())).post("/agent/invoke", json={"question": Q})
    )
    assert body["abstained"] is True and body["usage"]["total_tokens"] == 0


def test_usage_complete_true_on_normal_answer(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    _client(FixedPipeline(_answered())).post("/agent/invoke", json={"question": Q})
    assert _events(caplog)[-1]["usage_complete"] is True


def test_server_error_after_pipeline_reports_known_tokens(caplog, monkeypatch):
    """파이프라인이 끝난 뒤 변환에서 예외가 나도, 이미 받은 호출 토큰은 usage 로 보고한다."""
    import brag.app.server as server_mod

    caplog.set_level(logging.INFO, logger="brag.app")

    def broken(*a, **kw):
        raise RuntimeError("convert failed")

    monkeypatch.setattr(server_mod, "to_response", broken)
    res = _answered()
    res.llm_calls = [_call(100, 20)]
    body = _check_format(_client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q}))
    assert body["abstained"] is True and body["usage"]["total_tokens"] == 120
    ev = _events(caplog)[-1]
    assert ev["status"] == "server_error" and ev["usage_complete"] is True


def test_failed_attempt_marks_usage_incomplete(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    res = _answered()
    res.llm_calls = [
        _call(0, 0, attempt=0, error="InternalServerError: 503"),
        _call(100, 20, attempt=1),
    ]
    _client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q})
    assert _events(caplog)[-1]["usage_complete"] is False


def test_bad_request_log_has_usage_complete(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    _client(FixedPipeline(_answered())).post("/agent/invoke", content=b"not json")
    assert _events(caplog)[-1]["usage_complete"] is True


def test_every_manifest_document_has_response_id():
    """manifest 의 모든 문서가 응답 문서 ID 를 가진다 (빠지면 그 문서 인용이 조용히 근거에서 빠진다)."""
    import json

    docs = json.loads(open("data/manifest.json", encoding="utf-8").read())["documents"]
    doc_map = load_config("configs/base.yaml")["api"]["document_ids"]
    assert {d["document_id"] for d in docs} == set(doc_map)
    # 공지 규칙: 응답 ID = 원본 파일명에서 .pdf 를 뺀 값 (초기 설명서 2종은 내부 파일명이 달라 예외)
    for d in docs:
        if d["file_name"].upper().startswith(("QSG-", "MAN-")):
            assert doc_map[d["document_id"]] == d["file_name"].removesuffix(".pdf")
    assert {"MAN-INKJET-CVT830", "MAN-LASER-CVL2508"} <= ALLOWED_DOC_IDS  # 공지 v1 기본 2종
