"""요구사항 단위 근거 선택(brag.reason.select)과 D2 strict_match·경로 이식 시험 — 가짜 저장소만 사용(API·PDF 불필요)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from brag.reason.select import MISSING, SATISFIED, Selector, row_text_limit
from brag.retrieve.relation import RelationIndex, resolve_data_path
from brag.schemas import Chunk

T830, T930 = "DCP-T830DW", "MFC-T930DW"
DOC = "bro_inkjet_t830"


def chunk(cid, text="x", ctype="table_row", models=(T830,), page=7):
    return Chunk(
        chunk_id=cid, document_id=DOC, document_type="inkjet_manual", applicable_models=list(models),
        model_tag_source="table_row", title="b", section="s", page_start=page, page_end=page,
        source_url="u", version="v", collected_at=datetime(2026, 11, 26, tzinfo=UTC),
        chunk_type=ctype, text=text,
    )  # fmt: skip


def fact(model, attr, value, cid, status="stated", section="일반", units=None, tid="t1", fid=None):
    return {
        "fact_id": fid or f"{model}:{attr}", "model": model, "document_id": DOC, "table_id": tid,
        "pdf_page": 7, "section": section, "attribute_normalized": attr.replace(" ", ""),
        "attribute_raw": attr, "value_raw": value, "value_status": status, "unit": units or [],
        "measurement_mode": [], "measurement_standard": [], "footnote_texts": {},
        "source_chunk_ids": [cid], "applicability": {},
    }  # fmt: skip


C = {n: f"{DOC}:p0007:{n:04d}" for n in (210, 211, 212, 213, 214)}


@pytest.fixture
def facts_path(tmp_path):
    rows = [
        fact(T830, "스캔 속도", "평판 스캐너 : 3.35초", C[210], section="컬러 스캔 기능"),
        fact(T930, "스캔 속도", "평판 스캐너 : 3.35초", C[211], section="컬러 스캔 기능"),
        fact(
            T830, "자동 문서 급지대", "최대 20매(80g/m²)", C[212], units=["매"], section="용지 사용"
        ),
        fact(
            T830, "스캔 해상도", "광학 1,200 dpi", C[213], units=["dpi"], section="컬러 스캔 기능"
        ),
    ]
    p = tmp_path / "facts.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return p


@pytest.fixture
def sel(facts_path):
    return Selector(
        {
            "facts": str(facts_path),
            "coverage": True,
            "dynamic_k": True,
            "rows_quota": True,
            "keep_head": 1,
        }
    )


Q = f"{T830}, {T930} 의 스캔 속도는 각각 몇 초인가요?"


def test_requirements_per_model_and_states(sel):
    reqs, info = sel.requirements(Q, [T830, T930])
    assert info["applicable"] and {(r.model, r.clause) for r in reqs} == {
        (T830, "스캔속도"),
        (T930, "스캔속도"),
    }
    sel.assess(reqs, {C[210]})
    assert {r.model: r.status for r in reqs} == {T830: SATISFIED, T930: MISSING}


def test_requirements_empty_for_out_of_scope_and_dimension_mismatch(sel):
    assert sel.requirements(f"{T830} 설치 순서는?", [T830])[0] == []
    reqs, info = sel.requirements(f"{T830} 의 ADF 원고 폭과 길이 범위는?", [T830])
    assert reqs == [] and info["reason"] in ("dim_mismatch", "no_clause")


def test_coverage_adds_only_from_existing_candidates(sel):
    reqs, _ = sel.requirements(Q, [T830, T930])
    ctx = [chunk(C[210])]
    add, info = sel.coverage_add(reqs, ctx, [chunk(C[211]), chunk(C[214])])
    assert [c.chunk_id for c in add] == [C[211]] and info["states"][
        MISSING
    ] == 1  # 후보에 있는 MISSING 만 더함
    add2, info2 = sel.coverage_add(*[sel.requirements(Q, [T830, T930])[0]], ctx, [chunk(C[214])])
    assert add2 == [] and info2["unresolved"] == [
        f"{T930}|스캔속도"
    ]  # 후보에도 없으면 새로 만들지 않고 기록만


def test_dynamic_k_trims_only_when_all_requirements_satisfied(sel):
    reqs, _ = sel.requirements(Q, [T830, T930])
    ctx = [chunk(C[214]), chunk(C[210]), chunk(C[211]), chunk(C[212])]
    kept, info = sel.trim(reqs, ctx, True)
    ids = [c.chunk_id for c in kept]
    assert (
        C[212] not in ids and {C[210], C[211], C[214]} <= set(ids) and info["trimmed"] == [C[212]]
    )
    # 요구사항 하나가 MISSING 이면 줄이지 않는다(확신 없음)
    kept2, info2 = sel.trim(
        sel.requirements(Q, [T830, T930])[0],
        [chunk(C[214]), chunk(C[210]), chunk(C[212])],
        True,
    )
    assert len(kept2) == 3 and info2["fallback"] == "not_confident"
    # 요구사항이 없으면(범위 밖) 줄이지 않는다
    assert sel.trim([], ctx, True)[0] == ctx
    # 질문의 요구를 다 이해하지 못했으면(complete=False) 확신해도 줄이지 않는다
    assert sel.trim(reqs, ctx, False)[1]["fallback"] == "incomplete_requirements"


def test_rows_quota_orders_required_rows_first_and_protects_them_from_truncation(sel):
    reqs, _ = sel.requirements(Q, [T830, T930])
    rows = [chunk(C[214]), chunk(C[212]), chunk(C[211]), chunk(C[210])]
    ordered = sel.order_rows(rows, reqs)
    assert [c.chunk_id for c in ordered[:2]] == [C[210], C[211]]  # 요구사항 행을 먼저(모델마다 1개)
    req = sel.required_ids(reqs)
    assert row_text_limit(C[210], req, 300) == 800 and row_text_limit(C[214], req, 300) == 300


def test_strict_match_blocks_dimension_mismatched_facts_in_d2_injection(facts_path):
    chunks = {}
    off = RelationIndex(facts_path, chunks, strict=False)
    on = RelationIndex(facts_path, chunks, strict=True)
    q = f"{T830} 의 ADF 를 쓸 때 광학 해상도와 ADF 에 넣을 수 있는 원고 폭은?"
    assert off.lookup(q, [T830])  # 기존: ADF·해상도 별칭이 매수·해상도 사실을 모두 끌어옴
    got = on.lookup(q, [T830])
    assert C[212] not in got  # ADF 매수 사실은 폭·해상도 질문에 붙지 않는다
    assert (f"{T830}:자동 문서 급지대", "dim_mismatch") in on.last_excluded
    q2 = f"{T830} 의 ADF 에는 몇 장까지 넣을 수 있나요?"
    assert C[212] in on.lookup(q2, [T830])  # 매수를 물으면 정상 주입


def test_resolve_data_path_is_portable(tmp_path, monkeypatch):
    f = tmp_path / "sub" / "facts.jsonl"
    f.parent.mkdir()
    f.write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert (
        resolve_data_path("sub/facts.jsonl") == tmp_path / "sub" / "facts.jsonl"
    )  # 현재 폴더 기준
    monkeypatch.chdir(tmp_path / "sub")
    monkeypatch.setenv("BRAG_DATA_ROOT", str(tmp_path))
    assert (
        resolve_data_path("sub/facts.jsonl") == tmp_path / "sub" / "facts.jsonl"
    )  # $BRAG_DATA_ROOT 기준
    with pytest.raises(FileNotFoundError):
        resolve_data_path("nope/facts.jsonl")


def test_dynamic_k_keeps_question_related_chunks_from_other_documents(sel):
    # 요구사항(브로슈어 사실)이 충족돼도, 질문 핵심어와 충분히 겹치는 다른 청크(예: 설명서의 같은 항목)는 줄이지 않는다
    reqs, _ = sel.requirements(Q, [T830, T930])
    related = chunk(C[213], text="스캔 속도 설명 각 모델 몇 초 걸리는지", ctype="text")
    other = chunk(C[212], text="전혀 다른 내용 ㅋㅋ")
    ctx = [chunk(C[214]), chunk(C[210]), chunk(C[211]), other, related]
    kept, info = sel.trim(reqs, ctx, True, Q)
    ids = [c.chunk_id for c in kept]
    assert C[213] in ids and C[212] not in ids and info["trimmed"] == [C[212]]


def test_strict_match_skips_injection_when_a_question_model_is_outside_the_store(facts_path):
    idx = RelationIndex(facts_path, {}, strict=True)
    both = f"{T830} 와 MFC-L2885DW 의 스캔 속도는 각각 몇 초인가요?"
    assert (
        idx.lookup(both, [T830, "MFC-L2885DW"]) == []
        and idx.cells(both, [T830, "MFC-L2885DW"]) == {}
    )
    assert ("MFC-L2885DW", "model_not_in_store") in idx.last_excluded  # 제외 사유 기록
    assert idx.lookup(
        f"{T830} 의 스캔 속도는 몇 초인가요?", [T830]
    )  # 저장소 안의 모델만이면 정상 주입
    # strict 가 꺼져 있으면 기존 동작(범위 밖 모델은 조용히 걸러내고 나머지로 주입) 그대로
    assert RelationIndex(facts_path, {}, strict=False).lookup(both, [T830, "MFC-L2885DW"])
