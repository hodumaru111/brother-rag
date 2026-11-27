"""ESG(충분 근거 생성 층) 동작 테스트 — 가짜 사실 저장소·청크만 쓴다 (API·PDF 불필요)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from .relation_retrieval import RelationIndex
from .suff_audit import fact_hit, score_item
from .suff_gen import ESG, first_sentence

M = "DCP-T830DW"
FACT_CHUNK = "bro_inkjet_t830:p0007:0225"
LEGEND = "bro_inkjet_t830:p0006:0801"
TEXT = (
    "§ 브로슈어 사양표 > 컬러 인쇄 기능 (DCP-T830DW)\n"
    "DCP-T830DW | 컬러 인쇄 기능 > 인쇄 속도(ESAT) | 최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)\n"
    "각주 (i): ISO/IEC 24734 기준. 자세한 내용은 www.brother.com/rd/printspeed를 참조하세요.\n"
    "출처: 브로슈어 BRO-INKJET-T830 7쪽 (각주 정의 6쪽)"
)
DASH_CHUNK = "bro_inkjet_t830:p0007:0230"


def chunk(cid, doc, page, ctype, models, text, page_end=None):
    return SimpleNamespace(
        chunk_id=cid,
        document_id=doc,
        page_start=page,
        page_end=page_end or page,
        chunk_type=ctype,
        applicable_models=models,
        text=text,
    )


CHUNKS = {
    FACT_CHUNK: chunk(FACT_CHUNK, "bro_inkjet_t830", 7, "table_row", [M], TEXT),
    DASH_CHUNK: chunk(
        DASH_CHUNK, "bro_inkjet_t830", 7, "table_row", [M], "DCP-T830DW | 팩스 기능 > 모뎀 속도 | -"
    ),
    LEGEND: chunk(LEGEND, "bro_inkjet_t830", 6, "footnote", [M], "§ 범례", page_end=7),
}


def fact(cid, attr, value, status="stated"):
    return {
        "model": M, "document_id": "bro_inkjet_t830", "table_id": "t1", "attribute_normalized": attr.replace(" ", ""),
        "attribute_raw": attr, "section": None, "measurement_mode": ["ESAT"] if "ESAT" in attr else [],
        "source_chunk_ids": [cid], "value_status": status, "value_raw": value,
    }  # fmt: skip


@pytest.fixture
def esg(tmp_path):
    p = tmp_path / "facts.jsonl"
    rows = [
        fact(FACT_CHUNK, "인쇄 속도(ESAT)", "최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)"),
        fact(DASH_CHUNK, "모뎀 속도", "-", "dash_marked"),
    ]
    p.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8"
    )
    return ESG(RelationIndex(p, CHUNKS), attach=True, repair=True, checklist=True)


TEXTS = {k: v.text for k, v in CHUNKS.items()}


def test_first_sentence_drops_url_and_boilerplate():
    assert (
        first_sentence(
            "ISO/IEC 24734 기준. 자세한 내용은 www.brother.com/rd/printspeed를 참조하세요."
        )
        == "ISO/IEC 24734 기준."
    )


def test_attach_adds_basis_and_legend_when_value_used(esg):
    ans, legends = esg.attach_basis(
        "DCP-T830DW의 ESAT 속도는 최대 17.0 ipm(흑백), 16.5 ipm(컬러)입니다.", [FACT_CHUNK], TEXTS
    )
    assert "※ 인쇄 속도(ESAT): ISO/IEC 24734 기준." in ans
    assert legends == [LEGEND]  # 값 7쪽 + 각주 정의 6쪽을 함께 인용


def test_attach_skips_when_basis_already_stated_or_value_absent(esg):
    said = "ESAT 최대 17.0 ipm, 16.5 ipm이며 ISO/IEC 24734 기준입니다."
    ans, _ = esg.attach_basis(said, [FACT_CHUNK], TEXTS)
    assert ans == said
    other, legends = esg.attach_basis("다른 항목 99 입니다.", [FACT_CHUNK], TEXTS)
    assert (
        other == "다른 항목 99 입니다." and legends == []
    )  # 값이 쓰이지 않았으면 각주도 덧붙이지 않는다


Q = "DCP-T830DW의 ESAT 인쇄 속도는 얼마인가요?"
CHUNK_OBJS = [CHUNKS[FACT_CHUNK]]


def test_repair_T1_not_found_but_fact_in_context(esg):
    hint = esg.repair_hint(
        Q, [M], CHUNK_OBJS, "answered", "DCP-T830DW의 ESAT 속도는 설명서에서 확인되지 않습니다."
    )
    assert hint and "[1]" in hint and "확인되지 않음" in hint
    assert esg.stats["T1"] == 1


def test_repair_T2_partial_instead_of_refusal(esg):
    hint = esg.repair_hint(Q, [M], CHUNK_OBJS, "insufficient_evidence", "")
    assert hint and "전체를 거부하지 말고" in hint and esg.stats["T2"] == 1


def test_repair_not_triggered_without_matching_cell_or_when_answer_has_value(esg):
    assert (
        esg.repair_hint("DCP-T830DW의 소음은?", [M], CHUNK_OBJS, "insufficient_evidence", "")
        is None
    )  # 항목 셀 없음 → 진짜 근거 없음은 건드리지 않는다
    assert (
        esg.repair_hint(
            Q, [M], CHUNK_OBJS, "answered", "최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)입니다."
        )
        is None
    )
    assert (
        esg.repair_hint(Q, [M], [], "insufficient_evidence", "") is None
    )  # 컨텍스트에 사실 청크가 없으면 안 한다


def test_checklist_points_at_chunks_without_values_and_marks_dash(esg):
    cl = esg.checklist_hint(
        "DCP-T830DW의 모뎀 속도와 ESAT 인쇄 속도는?", [M], [CHUNKS[FACT_CHUNK], CHUNKS[DASH_CHUNK]]
    )
    assert cl and "근거 [1]" in cl and "근거 [2]" in cl
    assert "17.0" not in cl  # 값(정답)은 넣지 않고 위치만 가리킨다
    assert "'-' 로만 표기됨" in cl
    assert esg.checklist_hint("관계 없는 질문", [M], CHUNK_OBJS) is None


def test_semantic_free_proxy_scoring_sanity():
    assert fact_hit("최대 17.0 ipm", "17.0 ipm 입니다") == 1.0
    assert fact_hit("34 ppm", "20 ppm") == 0.0
    item = {
        "answerable": True,
        "key_facts": ["17.0 ipm"],
        "gold_evidence": [{"document_id": "bro_inkjet_t830", "page": 7}],
    }
    rec = {"status": "answered", "answer": "17.0 ipm", "citations": [FACT_CHUNK]}
    s = score_item(item, rec)
    assert s["answer"] == 1.0 and s["evidence"] == 1.0
