"""ESG subq(#139) 연결부 시험: 공통 매처 → Describe, 사실 저장소 → 구조적 EvidenceVerifier. #139 의 Requirement 와 같은 모양의 stub 으로 시험한다."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace

import pytest

from brag.reason.describe import describe_requirement, make_describe, verify_requirement
from brag.reason.engine import FactStore
from brag.schemas import Chunk

A, B = "DCP-T730DW", "MFC-T930DW"


@dataclass(frozen=True)
class Req:  # #139 brag.subq.requirements.Requirement 와 같은 필드
    requirement_id: str
    text: str
    models: tuple[str, ...]
    attributes: tuple[str, ...] = ()
    kind: str = "unknown"
    constraints: tuple[str, ...] = ()
    subattributes: tuple[str, ...] = ()
    units: tuple[str, ...] = ()
    operator: str = "UNKNOWN"


def fact(model, attr, value, status="stated", section="일반", units=None):
    return {
        "model": model, "document_id": "d", "pdf_page": 7, "section": section,
        "attribute_normalized": attr.replace(" ", ""), "attribute_raw": attr, "value_raw": value,
        "value_status": status, "unit": units or [], "measurement_mode": [],
        "measurement_standard": [], "footnote_texts": {}, "source_chunk_ids": [f"c:{model}:{attr}"],
        "applicability": {},
    }  # fmt: skip


@pytest.fixture
def store(tmp_path):
    rows = [
        fact(A, "제품 크기", "390mm x 343mm x 182.5mm (8.6kg)", units=["mm", "kg"]),
        fact(B, "제품 크기", "435mm x 418mm x 235mm (11.2kg)", units=["mm", "kg"]),
        fact(A, "디스플레이", "한 줄 LCD"),
        fact(B, "디스플레이", "컬러 LCD"),
        fact(A, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"),
    ]
    p = tmp_path / "f.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return FactStore.load(p)


def chunk(cid, models):
    return Chunk.model_construct(chunk_id=cid, applicable_models=list(models), text="x")


def test_describe_fills_verified_metadata_and_keeps_identity(store):
    req = Req("sq-1", f"{A}, {B} 중 무게가 10kg 이하인 모델은?", (A, B))
    out = describe_requirement(req, store)
    assert (out.requirement_id, out.text, out.models) == (req.requirement_id, req.text, req.models)
    assert out.attributes == ("제품크기",) and out.kind == "conditions" and out.operator == "AND"
    assert out.units == ("kg",) and any(c.startswith("cmp:") for c in out.constraints)
    assert "weight" in out.subattributes
    assert make_describe(store)(req) == out  # Describe 프로토콜 형태


def test_describe_leaves_unknown_or_marks_procedure_without_guessing(store):
    unknown = Req("sq-2", f"{A} 의 알 수 없는 항목", (A,))
    assert describe_requirement(unknown, store) == unknown  # 이해 못 하면 그대로(UNKNOWN 유지)
    proc = describe_requirement(Req("sq-3", f"{A} 설치 방법은?", (A,)), store)
    assert proc.kind == "procedure" and proc.attributes == ()
    neg = describe_requirement(Req("sq-4", f"{A}, {B} 중 디스플레이가 없는 모델은?", (A, B)), store)
    assert neg.operator == "NOT" and any(c.startswith("negate:") for c in neg.constraints)


def test_verifier_supported_only_with_witness_chunk_for_each_model(store):
    req = Req("sq-1", f"{A}, {B} 의 디스플레이 종류는?", (A, B))
    ok = verify_requirement(
        req, [chunk(f"c:{A}:디스플레이", [A]), chunk(f"c:{B}:디스플레이", [B])], store
    )
    assert ok.state == "supported" and len(ok.witness_ids) == 2
    # 한 모델의 근거 청크가 공급되지 않으면 UNKNOWN(없다는 증명이 아님)
    part = verify_requirement(req, [chunk(f"c:{A}:디스플레이", [A])], store)
    assert part.state == "unknown" and part.reason == "fact_chunk_not_in_supplied_context"
    # 청크가 있어도 그 청크의 적용 모델에 해당 모델이 없으면 모델 범위 불일치 → UNKNOWN
    wrong = verify_requirement(
        req, [chunk(f"c:{A}:디스플레이", [A]), chunk(f"c:{B}:디스플레이", [A])], store
    )
    assert wrong.state == "unknown"


def test_verifier_never_promotes_dash_or_partial_understanding(store):
    dash = verify_requirement(
        Req("sq-5", f"{A} 의 팩스 모뎀 속도는?", (A,)), [chunk("x", [A])], store
    )
    assert dash.state == "unknown" and dash.reason.startswith("fact_not_stated")
    partial = verify_requirement(
        Req(
            "sq-6",
            f"{A}, {B} 중 디스플레이가 있고 인터페이스가 있고 ADF 원고 길이가 긴 모델은?",
            (A, B),
        ),
        [],
        store,
    )
    assert partial.state == "unknown"
    assert replace(Req("s", "t", (A,)), kind="x").kind == "x"  # frozen dataclass replace 호환
