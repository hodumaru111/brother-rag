"""Opt-in prompt metadata and call-routing contracts; no paid calls."""

from pathlib import Path

import yaml

from brag.config import load_config
from brag.generate import generator, llm_steps
from brag.generate.context_format import compact_context
from brag.generate.llm import FakeBackend, LLMClient
from brag.generate.store import ChunkStore
from brag.pipeline import RagPipeline
from brag.runtime import Deadline
from brag.schemas import Chunk, RetrievalHit


def chunk(cid="laser_ko:p0001:0001", text="synthetic body", models=None):
    return Chunk(
        chunk_id=cid,
        document_id="laser_ko",
        document_type="laser_manual",
        applicable_models=models or ["MFC-L2805DW"],
        model_tag_source="document",
        title="synthetic",
        page_start=1,
        page_end=1,
        source_url="",
        version="test",
        collected_at="2026-11-27T00:00:00",
        text=text,
    )


def test_compact_scopes_preserve_bodies_and_nearest_full_reference():
    chunks = [
        chunk(),
        chunk("laser_ko:p0001:0002", "second"),
        chunk("laser_ko:p0001:0003", "third", ["DCP-L2605DW"]),
    ]
    formatted = compact_context(chunks)
    assert "(위 [1]와 같음)" in formatted
    assert formatted.count("MFC-L2805DW") == 1 and "DCP-L2605DW" in formatted
    assert all(c.text in formatted for c in chunks)


def test_native_b2_uses_dynamic_type_and_original_context():
    cfg = yaml.safe_load(Path("configs/integration/b2.yaml").read_text(encoding="utf-8"))
    backend = FakeBackend(["synthetic answer [1]."])
    client = LLMClient(load_config("configs/base.yaml"), backend=backend)
    result = generator.generate_answer(
        "MFC-L2805DW 질문",
        [chunk()],
        ["MFC-L2805DW"],
        Deadline(30),
        client,
        "v13",
        prompt_options={"b2_config": "configs/integration/b2.yaml"},
    )
    assert cfg["prompt_common"].strip() in backend.calls[0]
    assert cfg["prompt_types"]["spec"] in backend.calls[0]
    assert result.citations == [chunk().chunk_id]


def test_simple_gate_preserves_scope_conditions_and_default_off():
    settings = load_config("configs/experiments/DAY5_s2_v13.yaml")["optimization"]["rewrite"][
        "skip_simple"
    ]
    assert llm_steps.can_skip_decomposition("MFC-L2805DW 메모리 용량은?", settings)
    for question in [
        "MFC-L2805DW와 DCP-L2605DW 차이는?",
        "MFC-L2805DW 조건 이상인가요?",
        "HL-L2400D 메모리는?",
        "MFC-L2805DW 설정 방법은?",
    ]:
        assert not llm_steps.can_skip_decomposition(question, settings)
    assert not llm_steps.can_skip_decomposition("MFC-L2805DW 메모리는?", None)


def test_pipeline_simple_lookup_makes_only_generation_call(monkeypatch):
    cfg = load_config("configs/experiments/smoke.yaml")
    gate = load_config("configs/experiments/DAY5_s2_v13.yaml")["optimization"]["rewrite"][
        "skip_simple"
    ]
    cfg["optimization"]["rewrite"] = {"enabled": True, "method": "llm", "skip_simple": gate}
    backend = FakeBackend(["synthetic answer [1]."])
    c = chunk()

    class Retriever:
        def search(self, query, models, top_k):
            return [
                RetrievalHit(
                    chunk_id=c.chunk_id,
                    document_id=c.document_id,
                    page_start=1,
                    page_end=1,
                    applicable_models=c.applicable_models,
                    rank=1,
                    score=1,
                )
            ]

    def unexpected(*args, **kwargs):
        raise AssertionError("simple lookup must not call decomposition")

    monkeypatch.setattr(llm_steps, "decompose", unexpected)
    pipeline = RagPipeline(
        cfg, retriever=Retriever(), store=ChunkStore([c]), llm=LLMClient(cfg, backend=backend)
    )
    trace = {}
    result = pipeline.answer("MFC-L2805DW 메모리는?", Deadline(30), trace)
    assert trace["rewrite_skipped_simple"] and len(backend.calls) == 1
    assert [call.purpose for call in result.llm_calls] == ["generate"]
