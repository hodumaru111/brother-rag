"""RagPipeline 연결 테스트 — 가짜 검색기·가짜 LLM·가짜 청크 (PDF·색인·API 키·네트워크 없음)."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from brag.app.server import create_app
from brag.config import load_config
from brag.generate.llm import FakeBackend, LLMClient
from brag.generate.store import ChunkStore
from brag.pipeline import (
    DummyPipeline,
    RagPipeline,
    answer_with_timeout,
    build_pipeline,
    build_retriever,
    final_stage,
)
from brag.runtime import Deadline
from brag.schemas import Chunk, RetrievalHit, Stage, Status

IN_SCOPE = "MFC-L2805DW"
OUT_OF_SCOPE = "MFC-L2750DW"  # 대상 10개 밖 (brag.models.TARGET_MODELS 에 없음)
OTHER_TARGET = "HL-L2464DW"  # 대상 모델이지만 질문 모델과 다름


def _chunk(cid: str, title: str, models=(IN_SCOPE,)) -> Chunk:
    doc, page, _ = cid.split(":")
    return Chunk(
        chunk_id=cid,
        document_id=doc,
        document_type="laser_manual",
        applicable_models=list(models),
        model_tag_source="section",
        title=title,
        page_start=int(page[1:]),
        page_end=int(page[1:]),
        source_url="https://example.invalid/laser.pdf",
        version="KOR 버전 0",
        collected_at=datetime(2026, 11, 19),
        text=f"{title} 본문",
    )


C1 = _chunk("laser_ko:p0622:0001", "소비 전력")
C2 = _chunk("laser_ko:p0621:0003", "전원")
C3 = _chunk("laser_ko:p0100:0001", "용지 걸림")
OTHER = _chunk("laser_ko:p0300:0001", "다른 모델 전용", models=(OTHER_TARGET,))
STORE = ChunkStore([C1, C2, C3, OTHER])


def _hit(c_or_id, rank: int) -> RetrievalHit:
    cid = c_or_id if isinstance(c_or_id, str) else c_or_id.chunk_id
    doc, page, _ = cid.split(":")
    return RetrievalHit(
        chunk_id=cid,
        rank=rank,
        score=1.0 / rank,
        document_id=doc,
        page_start=int(page[1:]),
        page_end=int(page[1:]),
        applicable_models=[IN_SCOPE],
    )


class FakeRetriever:
    def __init__(self, hits=None, error: Exception | None = None) -> None:
        self.hits = hits if hits is not None else [_hit(C1, 1), _hit(C2, 2)]
        self.error = error
        self.calls: list[tuple[str, list[str], int]] = []

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        self.calls.append((query, list(models), top_k))
        if self.error:
            raise self.error
        return self.hits


def _cfg(path="configs/experiments/A_vector.yaml", **over):
    cfg = load_config(path)
    cfg["generation"] = {**cfg["generation"], "model": "fake-model"}
    cfg.update(over)
    return cfg


def _pipe(replies=("MFC-L2805DW의 피크 소비 전력은 약 920 W입니다 [1].",), *, cfg=None, **kw):
    cfg = cfg or _cfg()
    backend = FakeBackend(list(replies))
    retriever = kw.pop("retriever", FakeRetriever())
    store = kw.pop("store", STORE)
    pipe = RagPipeline(cfg, retriever=retriever, store=store, llm=LLMClient(cfg, backend=backend))
    return pipe, retriever, backend


Q = f"{IN_SCOPE}의 피크 소비 전력은 얼마입니까?"


def test_cache_reuses_only_exact_question_and_keeps_evidence():
    cfg = _cfg(optimization={"cache": {"enabled": True}})
    pipe, retriever, backend = _pipe(cfg=cfg, replies=["첫 답 [1].", "다른 답 [2]."])
    client = TestClient(create_app(cfg, pipeline=pipe, git_sha="test"))
    first, hit, different = [
        client.post("/agent/invoke", json={"question": q, "request_id": str(i)}).json()
        for i, q in enumerate([Q, Q, Q + " 추가 조건"])
    ]
    assert [r["usage"]["cache_hit"] for r in (first, hit, different)] == [False, True, False]
    assert hit["answer"] == first["answer"] and hit["evidence"] == first["evidence"]
    assert hit["retrieved_chunk_ids"] == first["retrieved_chunk_ids"]
    assert hit["usage"]["total_tokens"] == 0 and len(retriever.calls) == len(backend.calls) == 2
    assert different["answer"] != first["answer"]


def test_cache_does_not_reuse_generation_failure_or_return_mutable_state():
    cfg = _cfg(optimization={"cache": {"enabled": True}})
    pipe, _, backend = _pipe(cfg=cfg, replies=["인용 누락", "근거 [1]."])
    failed, success, hit = [pipe.answer(Q, Deadline(5)) for _ in range(3)]
    assert failed.status == Status.GENERATION_ERROR and failed.cache_hit is False
    assert success.cache_hit is False and success.llm_calls and hit.cache_hit is True
    assert hit.llm_calls == [] and len(backend.calls) == 2
    hit.citations.clear()
    assert pipe.answer(Q, Deadline(5)).citations == success.citations


# ───────────── 정상 흐름 ─────────────
def test_answered_end_to_end():
    pipe, retriever, backend = _pipe()
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.ANSWERED
    assert res.citations == [C1.chunk_id]
    assert res.detected_models == [IN_SCOPE]
    assert list(res.retrieval) == [Stage.VECTOR]
    assert [h.chunk_id for h in res.retrieval[Stage.VECTOR]] == [C1.chunk_id, C2.chunk_id]
    assert retriever.calls == [(Q, [IN_SCOPE], 20)]  # top_k 는 configs retrieval.vector.top_k
    assert len(backend.calls) == 1 and len(res.llm_calls) == 1


def test_result_has_no_chunk_text():
    pipe, _, _ = _pipe()
    dumped = pipe.answer(Q, Deadline(5)).model_dump_json()
    assert "본문" not in dumped  # 결과(=RunRecord 바탕)에는 ID 만, 본문 없음


# ───────────── 모델 판정 ─────────────
def test_out_of_scope_only_refuses_before_search():
    pipe, retriever, backend = _pipe()
    res = pipe.answer(f"{OUT_OF_SCOPE} 토너 교체 방법", Deadline(5))
    assert res.status == Status.INSUFFICIENT_EVIDENCE and res.error_stage == "out_of_scope"
    assert res.retrieval == {} and retriever.calls == [] and backend.calls == []


def test_mixed_models_search_only_targets():
    """혼합 질문: 검색·프롬프트의 '질문의 모델'·결과 detected_models 에 범위 밖 모델이 들어가지 않는다.
    (답변 정책은 팀 합의 대기 — docs/API.md 모델 코드 처리)"""
    pipe, retriever, backend = _pipe()
    res = pipe.answer(f"{IN_SCOPE}와 {OUT_OF_SCOPE}의 소비 전력", Deadline(5))
    assert retriever.calls[0][1] == [IN_SCOPE]
    assert f"질문의 모델: {IN_SCOPE}." in backend.calls[0]
    assert res.detected_models == [IN_SCOPE]


def test_no_model_searches_without_filter():
    pipe, retriever, _ = _pipe()
    res = pipe.answer("용지 걸림은 어떻게 해결합니까?", Deadline(5))
    assert retriever.calls[0][1] == [] and res.detected_models == []


def test_model_filter_off_passes_empty_models():
    cfg = _cfg()
    cfg["retrieval"] = {**cfg["retrieval"], "model_filter": False}
    pipe, retriever, _ = _pipe(cfg=cfg)
    pipe.answer(Q, Deadline(5))
    assert retriever.calls[0][1] == []


def test_model_filter_off_keeps_other_model_chunks_in_context():
    """model_filter 실험(끔)에서 C 가 다시 걸러 버리면 비교가 무의미해진다."""
    cfg = _cfg()
    cfg["retrieval"] = {**cfg["retrieval"], "model_filter": False}
    pipe, _, backend = _pipe(cfg=cfg, retriever=FakeRetriever([_hit(OTHER, 1), _hit(C1, 2)]))
    pipe.answer(Q, Deadline(5))
    assert "다른 모델 전용" in backend.calls[0]


# ───────────── 근거 선택 ─────────────
def test_context_skips_missing_and_other_model_chunks_and_caps_top_k_final():
    cfg = _cfg(top_k_final=2)
    hits = [_hit("laser_ko:p0001:0009", 1), _hit(OTHER, 2), _hit(C1, 3), _hit(C2, 4), _hit(C3, 5)]
    pipe, _, backend = _pipe(cfg=cfg, retriever=FakeRetriever(hits))
    res = pipe.answer(Q, Deadline(5))
    prompt = backend.calls[0]
    assert "[1] 소비 전력" in prompt and "[2] 전원" in prompt
    assert "[3]" not in prompt and "다른 모델 전용" not in prompt
    assert len(res.retrieval[Stage.VECTOR]) == 5  # 진단용 검색 결과는 그대로 보존
    assert res.citations == [C1.chunk_id]


def test_duplicate_hits_used_once():
    hits = [_hit(C1, 1), _hit(C1, 2), _hit(C2, 3)]
    pipe, _, backend = _pipe(retriever=FakeRetriever(hits))
    pipe.answer(Q, Deadline(5))
    assert "[2] 전원" in backend.calls[0] and "[3]" not in backend.calls[0]


class SlowRetriever(FakeRetriever):
    def __init__(self, deadline: Deadline) -> None:
        super().__init__()
        self.deadline = deadline

    def search(self, query, models, top_k):
        self.deadline.seconds = 0  # 검색이 시간을 다 쓴 상황
        return super().search(query, models, top_k)


def test_timeout_during_retrieval_is_blamed_on_retrieve():
    d = Deadline(5)
    pipe, _, backend = _pipe(retriever=SlowRetriever(d))
    res = pipe.answer(Q, d)
    assert res.status == Status.TIMEOUT and res.error_stage == "retrieve"
    assert res.retrieval[Stage.VECTOR] and backend.calls == []


@pytest.mark.parametrize("value", [0, None])
def test_bad_top_k_config_is_clear_error(value):
    cfg = _cfg()
    cfg["retrieval"] = {**cfg["retrieval"], "vector": {"top_k": value}}
    with pytest.raises(ValueError, match="retrieval.vector.top_k"):
        _pipe(cfg=cfg)


def test_no_hits_refuses_without_llm():
    pipe, _, backend = _pipe(retriever=FakeRetriever([]))
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.INSUFFICIENT_EVIDENCE and backend.calls == []
    assert res.retrieval == {Stage.VECTOR: []}


# ───────────── 오류 ─────────────
def test_retriever_error_is_retrieval_error():
    pipe, _, backend = _pipe(retriever=FakeRetriever(error=RuntimeError("index broken")))
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.RETRIEVAL_ERROR and res.error_stage == "retrieve"
    assert res.retrieval == {} and backend.calls == []
    assert res.detected_models == [IN_SCOPE]


def test_missing_retriever_is_not_implemented():
    pipe, _, _ = _pipe(retriever=None)
    pipe.retriever = None
    res, _ = answer_with_timeout(pipe, Q, 5)
    assert res.status == Status.RETRIEVAL_ERROR and res.error_stage == "not_implemented"


def test_generation_failure_keeps_retrieval():
    pipe, _, _ = _pipe(replies=[ConnectionError("a"), ConnectionError("b")])
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.GENERATION_ERROR and res.error_stage == "generate"
    assert res.retrieval[Stage.VECTOR] and len(res.llm_calls) == 2


# ───────────── 설정·데이터 점검 ─────────────
@pytest.mark.parametrize(
    ("path", "stage", "top_k"),
    [
        ("configs/experiments/A_vector.yaml", Stage.VECTOR, 20),
        ("configs/experiments/B_hybrid.yaml", Stage.HYBRID, 20),
        ("configs/experiments/C_rerank.yaml", Stage.RERANK, 20),  # rerank 는 top_n
    ],
)
def test_final_stage_from_config(path, stage, top_k):
    pipe, _, _ = _pipe(cfg=_cfg(path))
    assert (pipe.stage, pipe.search_top_k) == (stage, top_k)


def test_final_stage_requires_a_stage():
    with pytest.raises(ValueError):
        final_stage([])


@pytest.mark.parametrize(
    "bad",
    [
        _chunk("laser_ko:p0634:0001", "PDF 범위 밖 페이지"),  # 레이저 PDF 는 633쪽
        _chunk("faq_x:p0001:0001", "응답 문서 ID 가 없는 문서"),
    ],
)
def test_unanswerable_chunks_fail_at_startup(bad):
    with pytest.raises(ValueError, match="응답할 수 없는 청크 1개"):
        _pipe(store=ChunkStore([C1, bad]))


def test_all_hits_missing_from_store_is_retrieval_error():
    """색인과 청크 파일 버전이 다르면 정상 거부가 아니라 오류로 기록."""
    hits = [_hit("laser_ko:p0001:0009", 1), _hit("laser_ko:p0002:0009", 2)]
    pipe, _, backend = _pipe(retriever=FakeRetriever(hits))
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.RETRIEVAL_ERROR and res.error_stage == "store_mismatch"
    assert backend.calls == [] and len(res.retrieval[Stage.VECTOR]) == 2


def test_empty_store_fails_at_startup():
    with pytest.raises(ValueError, match="청크가 0개"):
        _pipe(store=ChunkStore([]))


def test_unknown_prompt_version_fails_at_startup():
    cfg = _cfg()
    cfg["generation"] = {**cfg["generation"], "prompt_version": "v999"}
    with pytest.raises(FileNotFoundError):
        _pipe(cfg=cfg)


def test_default_store_missing_file_fails_fast(tmp_path):
    cfg = _cfg()
    cfg["data"] = {**cfg["data"], "chunks": str(tmp_path / "none.jsonl")}
    with pytest.raises(FileNotFoundError):
        RagPipeline(cfg, llm=LLMClient(cfg, backend=FakeBackend([])))


# ───────────── API 서버 연결 ─────────────
def test_server_uses_pipeline_store_for_evidence():
    pipe, _, _ = _pipe()
    client = TestClient(create_app(_cfg(), pipeline=pipe, git_sha="test"))
    body = client.post("/agent/invoke", json={"question": Q, "request_id": "r1"}).json()
    assert body["abstained"] is False
    assert body["evidence"] == [
        {
            "document_id": "MAN-LASER-CVL2508",
            "pdf_page": 622,
            "title": "소비 전력",
            "section": None,
            "url": "https://example.invalid/laser.pdf",
        }
    ]
    assert body["retrieved_chunk_ids"] == ["MAN-LASER-CVL2508#p622#01", "MAN-LASER-CVL2508#p621#03"]


# ───────────── 단계별 검색 결과 (#32 B 협의) ─────────────
class StageRetriever:
    """search_stages 로 단계별 결과를 요청마다 새로 돌려주는 검색기."""

    def __init__(self, stages) -> None:
        self.stages = stages
        self.calls = 0

    def search_stages(self, query, models, top_k):
        self.calls += 1
        return {stage: list(hits) for stage, hits in self.stages.items()}

    def search(self, query, models, top_k):  # search_stages 가 있으면 쓰이지 않아야 함
        raise AssertionError("search_stages 가 있으면 search 를 부르지 않는다")


def test_stage_results_are_all_recorded_and_final_stage_is_used():
    stages = {
        "vector": [_hit(C3, 1), _hit(C1, 2)],
        "bm25": [_hit(C2, 1)],
        "hybrid": [_hit(C1, 1), _hit(C3, 2), _hit(C2, 3)],
        "rerank": [_hit(C2, 1), _hit(C1, 2)],
    }
    retriever = StageRetriever(stages)
    pipe, _, backend = _pipe(cfg=_cfg("configs/experiments/C_rerank.yaml"), retriever=retriever)
    res = pipe.answer(Q, Deadline(5))
    assert set(res.retrieval) == {Stage.VECTOR, Stage.BM25, Stage.HYBRID, Stage.RERANK}
    assert [h.chunk_id for h in res.retrieval[Stage.HYBRID]] == [
        C1.chunk_id,
        C3.chunk_id,
        C2.chunk_id,
    ]
    # 생성 컨텍스트는 최종 단계(rerank) 순서: [1]=전원(C2), [2]=소비 전력(C1)
    assert "[1] 전원" in backend.calls[0] and "[2] 소비 전력" in backend.calls[0]
    assert retriever.calls == 1


def test_stage_results_feed_server_response_from_final_stage_only():
    stages = {"vector": [_hit(C3, 1)], "rerank": [_hit(C1, 1), _hit(C2, 2)]}
    pipe, _, _ = _pipe(
        cfg=_cfg("configs/experiments/C_rerank.yaml"), retriever=StageRetriever(stages)
    )
    client = TestClient(create_app(_cfg(), pipeline=pipe, git_sha="test"))
    body = client.post("/agent/invoke", json={"question": Q, "request_id": "r1"}).json()
    assert body["retrieved_chunk_ids"] == ["MAN-LASER-CVL2508#p622#01", "MAN-LASER-CVL2508#p621#03"]


def test_unknown_stage_name_is_retrieval_error():
    pipe, _, backend = _pipe(retriever=StageRetriever({"dense_v2": [_hit(C1, 1)]}))
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.RETRIEVAL_ERROR and res.error_stage == "retrieve"
    assert backend.calls == []


@pytest.mark.parametrize(
    ("config", "stages", "match"),
    [
        # 설정은 rerank 까지인데 결과에 rerank 가 없음 -> 조용히 hybrid 를 쓰지 않고 오류
        ("configs/experiments/C_rerank.yaml", {"vector": [], "hybrid": []}, "최종 단계 'rerank'"),
        # 설정은 vector 뿐인데 rerank 결과가 옴 -> 실험 조건 불일치
        ("configs/experiments/A_vector.yaml", {"vector": [], "rerank": []}, "설정에 없는"),
    ],
)
def test_stage_results_must_match_config(config, stages, match):
    hits = {k: [_hit(C1, 1)] for k in stages}
    pipe, _, backend = _pipe(cfg=_cfg(config), retriever=StageRetriever(hits))
    res = pipe.answer(Q, Deadline(5))
    assert res.status == Status.RETRIEVAL_ERROR and res.error_stage == "retrieve"
    assert match in res.error_message and backend.calls == []


# ───────────── 검색기 생성 연결 (retrieval.factory) ─────────────
FACTORY_MODULE = "fake_brag_retrievers"


@pytest.fixture
def factory_module(monkeypatch):
    """configs retrieval.factory 가 가리킬 가짜 B 모듈."""
    import sys
    import types

    mod = types.ModuleType(FACTORY_MODULE)
    mod.received = []

    def build_retriever(cfg):
        mod.received.append(cfg)
        return FakeRetriever()

    def broken(cfg):
        raise RuntimeError("index file missing")

    mod.build_retriever = build_retriever
    mod.broken = broken
    mod.not_a_retriever = lambda cfg: object()
    monkeypatch.setitem(sys.modules, FACTORY_MODULE, mod)
    return mod


def _with_factory(spec, path="configs/experiments/A_vector.yaml"):
    cfg = _cfg(path)
    cfg["retrieval"] = {**cfg["retrieval"], "factory": spec}
    return cfg


def test_factory_null_means_no_retriever():
    assert load_config("configs/base.yaml")["retrieval"]["factory"] is None
    assert build_retriever(_with_factory(None)) is None


def test_factory_builds_retriever_once_with_cfg(factory_module):
    cfg = _with_factory(f"{FACTORY_MODULE}:build_retriever")
    retriever = build_retriever(cfg)
    assert isinstance(retriever, FakeRetriever) and factory_module.received == [cfg]


@pytest.mark.parametrize(
    ("spec", "error", "match"),
    [
        ("brag.retrieve.vector.build_retriever", ValueError, "모듈:함수"),  # ':' 없음
        (f"{FACTORY_MODULE}:nope", ValueError, "찾을 수 없습니다"),
        ("no_such_module_xyz:build", ModuleNotFoundError, "no_such_module_xyz"),
        (f"{FACTORY_MODULE}:broken", RuntimeError, "index file missing"),
        (f"{FACTORY_MODULE}:not_a_retriever", ValueError, "search"),
    ],
)
def test_bad_factory_fails_at_startup(factory_module, spec, error, match):
    with pytest.raises(error, match=match):
        build_retriever(_with_factory(spec))


def test_build_pipeline_wires_factory_retriever(factory_module, tmp_path, monkeypatch):
    """서버·run.py 가 쓰는 build_pipeline 경로에서 B 검색기가 RagPipeline 에 연결된다."""
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-not-real")  # LLM 클라이언트 생성만, 호출 없음
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("\n".join(c.model_dump_json() for c in [C1, C2]) + "\n", encoding="utf-8")
    cfg = load_config("configs/experiments/A_vector.yaml")
    cfg["retrieval"] = {**cfg["retrieval"], "factory": f"{FACTORY_MODULE}:build_retriever"}
    cfg["data"] = {**cfg["data"], "chunks": str(chunks)}
    pipe = build_pipeline(cfg)
    assert isinstance(pipe, RagPipeline) and isinstance(pipe.retriever, FakeRetriever)
    assert len(factory_module.received) == 1


def test_smoke_dummy_ignores_factory(factory_module):
    """smoke(dummy)는 검색기·청크·LLM 없이 계속 실행된다 — factory 가 잘못돼도 부르지 않음."""
    cfg = load_config("configs/experiments/smoke.yaml")
    cfg["retrieval"] = {**cfg["retrieval"], "factory": f"{FACTORY_MODULE}:broken"}
    pipe = build_pipeline(cfg)
    assert isinstance(pipe, DummyPipeline) and factory_module.received == []
    res, _ = answer_with_timeout(pipe, Q, 5)
    assert res.status == Status.INSUFFICIENT_EVIDENCE
