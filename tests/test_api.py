"""Runner API 규격 v1 형식·회귀 테스트 (docs/API.md). 공개·자체 테스트 데이터만 쓴다."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from brag.app.contract import MAX_EVIDENCE, MAX_RESPONSE_BYTES, MAX_RETRIEVED_CHUNK_IDS
from brag.app.convert import to_internal_chunk_id, to_response_chunk_id
from brag.app.server import create_app
from brag.config import load_config
from brag.runtime import Deadline
from brag.schemas import Chunk, PipelineResult, RetrievalHit, Stage, Status

ALLOWED_DOC_IDS = {"MAN-INKJET-CVT830", "MAN-LASER-CVL2508"}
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


def _answered() -> PipelineResult:
    rerank = [_hit("laser_ko:p0622:0001", 1), _hit("laser_ko:p0621:0003", 2)]
    rerank += [_hit(f"laser_ko:p{100 + i:04d}:0001", 3 + i) for i in range(30)]
    return PipelineResult(
        answer="MFC-L2805DW의 피크 소비 전력은 약 920 W입니다.",
        status=Status.ANSWERED,
        citations=["laser_ko:p0622:0001", "laser_ko:p0622:0002", "laser_ko:p0621:0003"],
        retrieval={Stage.VECTOR: [_hit("laser_ko:p0001:0001", 1)], Stage.RERANK: rerank},
    )


def _client(pipeline, sha="abc1234", lookup=None, **api_over) -> TestClient:
    return TestClient(create_app(_cfg(**api_over), pipeline, lookup=lookup, git_sha=sha))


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
    return body


# ───────────── /health ─────────────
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
def test_answered_mapping():
    r = _client(FixedPipeline(_answered())).post(
        "/agent/invoke", json={"question": Q, "request_id": "r-1"}
    )
    body = _check_format(r)
    assert body["abstained"] is False
    # 같은 (문서, 페이지) 인용은 하나로, 문서 ID 는 공식 ID, pdf_page 는 page_start 그대로
    assert [(e["document_id"], e["pdf_page"]) for e in body["evidence"]] == [
        ("MAN-LASER-CVL2508", 622),
        ("MAN-LASER-CVL2508", 621),
    ]
    # 최종 단계(rerank) 순위대로, 최대 20개, 규격 표기
    ids = body["retrieved_chunk_ids"]
    assert ids[:2] == ["MAN-LASER-CVL2508#p622#01", "MAN-LASER-CVL2508#p621#03"]
    assert len(ids) == MAX_RETRIEVED_CHUNK_IDS


def test_evidence_uses_chunk_store_when_available():
    chunk = Chunk(
        chunk_id="laser_ko:p0622:0001",
        document_id="laser_ko",
        document_type="laser_manual",
        applicable_models=["MFC-L2805DW"],
        model_tag_source="section",
        title="소비 전력",
        section="사양",
        page_start=622,
        page_end=622,
        source_url="",
        version="KOR 버전 0",
        collected_at=datetime(2026, 11, 19),
        text="본문은 응답에 나오면 안 됨",
    )
    lookup = {chunk.chunk_id: chunk}.get
    r = _client(FixedPipeline(_answered()), lookup=lookup).post(
        "/agent/invoke", json={"question": Q}
    )
    body = _check_format(r)
    assert body["evidence"][0] == {
        "document_id": "MAN-LASER-CVL2508",
        "pdf_page": 622,
        "title": "소비 전력",
        "section": "사양",
        "url": None,
    }
    assert "본문" not in r.text


def test_unknown_document_dropped():
    res = PipelineResult(answer="답", status=Status.ANSWERED, citations=["faq_x:p0001:0001"])
    body = _check_format(_client(FixedPipeline(res)).post("/agent/invoke", json={"question": Q}))
    assert body["evidence"] == []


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
    events = [json.loads(rec.getMessage()) for rec in caplog.records if rec.name == "brag.app"]
    # 응답은 거부 형식이지만 내부 status 는 정상 거부로 바뀌지 않는다
    assert events[-1]["status"] == "generation_error"
    assert events[-1]["request_id"] == "r-err"
    # 로그에 질문 원문을 남기지 않는다
    assert all(Q not in rec.getMessage() for rec in caplog.records)


def test_not_implemented_pipeline_is_retrieval_error(caplog):
    caplog.set_level(logging.INFO, logger="brag.app")
    r = _client(FixedPipeline(exc=NotImplementedError("todo"))).post(
        "/agent/invoke", json={"question": Q}
    )
    _check_format(r)
    assert json.loads(caplog.records[-1].getMessage())["status"] == "retrieval_error"


def test_timeout_returns_within_limit():
    c = _client(SlowPipeline(), server_timeout_s=0.3)
    t0 = time.perf_counter()
    body = _check_format(c.post("/agent/invoke", json={"question": Q}))
    assert time.perf_counter() - t0 < 1.5
    assert body["abstained"] is True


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
    assert to_response_chunk_id("unknown:p0001:0001", doc_map) is None
