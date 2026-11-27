"""#139(brag.subq) 가 병합된 뒤에만 실행되는 통합 시험: 공통 매처 Describe + 구조적 EvidenceVerifier 를 실제 build_plan·trace_evidence 에 꽂는다.
#139 가 없으면 건너뛴다(이 브랜치는 #139 코드를 포함하지 않는다)."""

from __future__ import annotations

import json

import pytest

pytest.importorskip("brag.subq")

from brag.subq.requirements import State, build_plan  # noqa: E402
from brag.subq.tracking import Check, QuerySource, trace_evidence  # noqa: E402

from brag.reason.describe import make_describe, make_verifier  # noqa: E402
from brag.reason.engine import FactStore  # noqa: E402
from brag.schemas import Chunk, RetrievalHit  # noqa: E402

A = "DCP-T730DW"


def _store(tmp_path):
    row = {
        "model": A, "document_id": "d", "pdf_page": 6, "section": "일반",
        "attribute_normalized": "디스플레이", "attribute_raw": "디스플레이", "value_raw": "한 줄 LCD",
        "value_status": "stated", "unit": [], "measurement_mode": [], "measurement_standard": [],
        "footnote_texts": {}, "source_chunk_ids": ["c1"], "applicability": {},
    }  # fmt: skip
    p = tmp_path / "f.jsonl"
    p.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    return FactStore.load(p)


def test_describe_and_verifier_plug_into_subq(tmp_path):
    store = _store(tmp_path)
    q = f"{A} 의 디스플레이 종류와 설치 방법은?"
    plan = build_plan(q, [q, f"{A} 디스플레이"], describe=make_describe(store))
    req = plan.requirements[0]
    assert req.attributes == ("디스플레이",) and req.models == (A,)
    chunk = Chunk.model_construct(chunk_id="c1", applicable_models=[A], text="x")
    hit = RetrievalHit.model_construct(chunk_id="c1", rank=1, score=0.0, applicable_models=[A])
    ver = make_verifier(store)

    def verifier(r, chunks):
        v = ver(r, chunks)
        return Check(State(v.state), v.reason, v.witness_ids)

    src = (QuerySource(req.requirement_id, req.text, ("c1",)),)
    (trace,) = trace_evidence(plan, [hit], [chunk], src, verifier=verifier)
    assert trace.check.state == State.SUPPORTED and trace.check.witness_ids == ("c1",)
