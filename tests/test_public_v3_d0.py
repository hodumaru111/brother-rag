"""D0 registration, citation contract and corrupt-index rejection (API zero)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from brag.app.convert import to_internal_chunk_id, to_response, to_response_chunk_id
from brag.config import load_config
from brag.schemas import Chunk, PipelineResult, RetrievalHit, Stage, Status

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("public_v3", ROOT / "scripts/public_v3_d0.py")
v3 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(v3)
CFG = load_config(ROOT / "configs/experiments/DAY5_v13_bro_v3_d0.yaml")
DOCS = json.loads((ROOT / "data/manifest.json").read_text(encoding="utf-8"))["documents"]


def test_registration_and_opt_in_config():
    assert len(DOCS) == 6 and sum(d["pages"] for d in DOCS) == 1122
    base = load_config(
        ROOT / "configs/experiments/B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml"
    )
    assert CFG["retrieval"] == base["retrieval"]
    assert CFG["generation"] == base["generation"]
    assert CFG["optimization"] == base["optimization"]
    assert CFG["data"]["chunks"] != base["data"]["chunks"]
    assert CFG["data"]["index_dir"] != base["data"]["index_dir"]


@pytest.mark.parametrize("entry", DOCS[4:])
def test_brochure_api_contract(entry):
    row = dict(
        chunk_id=f"{entry['document_id']}:p0001:0001",
        document_id=entry["document_id"],
        document_type=entry["document_type"],
        applicable_models=entry["models"],
        model_tag_source="document",
        title=entry["title"],
        page_start=1,
        page_end=1,
        source_url=entry["source_url"],
        version=entry["version"],
        collected_at=entry["collected_at"],
        text="synthetic protected body",
    )
    chunk = Chunk.model_validate(row)
    doc_map = CFG["api"]["document_ids"]
    rid = to_response_chunk_id(chunk.chunk_id, doc_map)
    assert rid == entry["file_name"].removesuffix(".pdf") + "#p1#01"
    assert to_internal_chunk_id(rid, doc_map) == chunk.chunk_id
    hit = RetrievalHit(
        chunk_id=chunk.chunk_id,
        rank=1,
        score=1,
        document_id=chunk.document_id,
        page_start=1,
        page_end=1,
        applicable_models=chunk.applicable_models,
    )
    result = PipelineResult(
        answer="synthetic answer",
        status=Status.ANSWERED,
        detected_models=chunk.applicable_models,
        citations=[chunk.chunk_id],
        retrieval={Stage.VECTOR: [hit]},
    )
    response, dropped = to_response(
        result, CFG["api"], lambda cid: chunk if cid == chunk.chunk_id else None
    )
    assert dropped == 0 and response.evidence[0].pdf_page == 1
    assert response.evidence[0].document_id == entry["file_name"].removesuffix(".pdf")
    assert chunk.text not in response.model_dump_json()
    result.status = Status.INSUFFICIENT_EVIDENCE
    response, _ = to_response(result, CFG["api"])
    assert response.abstained and response.evidence == [] and response.retrieved_chunk_ids == [rid]
