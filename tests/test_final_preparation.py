"""New integration seams only. Reuses prior fake pipeline fixtures; no eval replay."""

import ast
import json
from pathlib import Path

from test_pipeline import C1, STORE, FakeRetriever, Q, _cfg

from brag.config import load_config
from brag.generate.llm import FakeBackend, LLMClient
from brag.pipeline import RagPipeline, answer_with_timeout, build_pipeline
from brag.runtime import Deadline
from brag.schemas import PipelineResult, Status
from brag.subq.execution import ObservedPipeline, capture_queries
from brag.subq.instrumentation import finalize_capture, record_generation, record_selection


def pipeline(cls, enabled):
    cfg = _cfg()
    cfg.setdefault("optimization", {})["subq"] = {"enabled": enabled}
    backend = FakeBackend(["Synthetic response [1]."])
    pipe = cls(cfg, retriever=FakeRetriever(), store=STORE, llm=LLMClient(cfg, backend=backend))
    return pipe, backend


def test_real_answer_worker_captures_query_selection_prompt_without_bodies():
    p, backend = pipeline(ObservedPipeline, True)
    tr = {}
    result, _ = answer_with_timeout(p, Q, 5, tr)
    summary = tr["subq"]
    assert summary["queries"][0]["query_id"] == "query-0"
    assert summary["selected_ids"] and summary["delivered_ids"]
    assert len(summary["prompt_sha256"]) == 1 and len(backend.calls) == 1
    assert summary["citations"] == tuple(result.citations)
    assert C1.text not in json.dumps(summary, ensure_ascii=False)
    assert summary["requirements"][0]["state"] == "UNKNOWN"


def test_disabled_observer_keeps_existing_prompt_response_and_call_count():
    base, a = pipeline(RagPipeline, False)
    observed, b = pipeline(ObservedPipeline, False)
    expected = base.answer(Q, Deadline(5))
    tr = {}
    actual = observed.answer(Q, Deadline(5), tr)
    assert actual.answer == expected.answer and actual.citations == expected.citations
    assert actual.retrieval == expected.retrieval and a.calls == b.calls
    assert "subq" not in tr


def test_factory_selects_observed_pipeline_only_when_enabled(monkeypatch):
    import brag.pipeline as module

    cfg = _cfg()
    cfg.setdefault("optimization", {})["subq"] = {"enabled": True}
    fake = LLMClient(cfg, backend=FakeBackend([]))
    monkeypatch.setattr(module.ChunkStore, "from_jsonl", lambda _: STORE)
    monkeypatch.setattr(module, "LLMClient", lambda _: fake)
    monkeypatch.setattr(module, "build_retriever", lambda _: FakeRetriever())
    assert isinstance(build_pipeline(cfg), ObservedPipeline)
    cfg["optimization"]["subq"]["enabled"] = False
    assert type(build_pipeline(cfg)) is RagPipeline


def test_actual_generation_boundary_hashes_transformed_body_and_never_infers_loss():
    with capture_queries(enabled=True) as cap:
        record_selection([C1])
        record_generation([C1.model_copy(update={"text": "short synthetic"})], "short synthetic")
        summary = finalize_capture(cap, PipelineResult(status=Status.ANSWERED))
    assert summary["selected_body_sha256"] != summary["delivered_body_sha256"]
    assert summary["compression_loss"] == "UNKNOWN"
    assert "short synthetic" not in json.dumps(summary)


def test_unrecognized_prompt_transformation_keeps_delivery_unknown():
    with capture_queries(enabled=True) as cap:
        record_generation([C1], "unrelated template output")
    assert cap.delivered is None


def test_same_condition_prompt_configs_and_common_reranker_parent():
    a = load_config("configs/final_preparation/bge_v16.yaml")
    b = load_config("configs/final_preparation/bge_v17.yaml")
    a.pop("name")
    b.pop("name")
    b["generation"]["prompt_version"] = a["generation"]["prompt_version"]
    assert a == b and not a["integration_review"]["approved"]
    c = load_config("configs/experiments/DAY5_reranker_bge_candidate.yaml")
    assert c["optimization"]["subq"] == a["optimization"]["subq"]
    assert c["data"] == a["data"]


def test_existing_quantize_forwarding_preserved_without_model_load():
    tree = ast.parse(Path("src/brag/pipeline.py").read_text(encoding="utf-8-sig"))
    assert any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "CrossEncoderReranker"
        and any(k.arg == "quantize" for k in n.keywords)
        for n in ast.walk(tree)
    )
