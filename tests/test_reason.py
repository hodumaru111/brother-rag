"""동반 각주 근거 검증(reason.footnote)과 결정론 추론 엔진(reason.engine) 테스트 — 가짜 데이터만 쓴다(API·PDF 불필요)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from brag.app.convert import to_response
from brag.reason.engine import FALSE, TRUE, UNKNOWN, FactStore, analyze, evaluate, render
from brag.reason.footnote import companion_chunks, footnote_notes, verify_legend
from brag.reason.hook import Reasoner
from brag.schemas import Chunk, PipelineResult, RetrievalHit, Stage, Status

T830, T730, T930 = "DCP-T830DW", "DCP-T730DW", "MFC-T930DW"


def chunk(cid, page, ctype, models, text, end=None, doc="bro_inkjet_t830"):
    return Chunk(
        chunk_id=cid,
        document_id=doc,
        document_type="inkjet_manual",
        applicable_models=models,
        model_tag_source="table_row" if ctype == "table_row" else "document",
        title="브로슈어",
        section="s",
        page_start=page,
        page_end=end or page,
        source_url="u",
        version="v",
        collected_at=datetime(2026, 11, 26, tzinfo=UTC),
        chunk_type=ctype,
        text=text,
    )


VAL = chunk(
    "bro_inkjet_t830:p0007:0225",
    7,
    "table_row",
    [T830],
    "§ 브로슈어 사양표 > 컬러 인쇄 기능 (DCP-T830DW)\n"
    "DCP-T830DW | 컬러 인쇄 기능 > 인쇄 속도(ESAT) | 최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)\n"
    "각주 (i): ISO/IEC 24734 기준. 자세한 내용은 www.brother.com/rd/printspeed를 참조하세요.\n"
    "출처: 브로슈어 BRO-INKJET-T830 7쪽 (각주 정의 6쪽)",
)
LEGEND_TEXT = (
    "§ 브로슈어 각주 범례·안내\n"
    "각주 (i): ISO/IEC 24734 기준. 자세한 내용은 www.brother.com/rd/printspeed를 참조하세요.  [6쪽]\n"
    "각주 (ii): ISO/IEC 17629 기준.  [6쪽]"
)
LEGEND = chunk("bro_inkjet_t830:p0006:0801", 6, "footnote", [T730, T830, T930], LEGEND_TEXT, end=7)
OTHER = chunk("bro_inkjet_t830:p0005:0001", 5, "text", [T730, T830, T930], "관계 없는 쪽")


# ───────── 동반 각주 근거 ─────────
def test_verify_legend_positive():
    assert verify_legend(VAL, LEGEND) == ["i"]
    assert companion_chunks([VAL], [LEGEND, OTHER], [T830]) == [LEGEND]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda: chunk(
            LEGEND.chunk_id,
            6,
            "footnote",
            [T730, T830, T930],
            LEGEND_TEXT.replace("24734", "99999"),
            end=7,
        ),
        lambda: chunk(LEGEND.chunk_id, 3, "footnote", [T730, T830, T930], LEGEND_TEXT, end=4),
        lambda: chunk(LEGEND.chunk_id, 6, "footnote", [T730], LEGEND_TEXT, end=7),
        lambda: chunk(LEGEND.chunk_id, 6, "text", [T730, T830, T930], LEGEND_TEXT, end=7),
        lambda: chunk(
            "bro_laser_l2805:p0006:0801",
            6,
            "footnote",
            [T730, T830, T930],
            LEGEND_TEXT,
            end=7,
            doc="bro_laser_l2805",
        ),
        lambda: chunk(
            LEGEND.chunk_id,
            6,
            "footnote",
            [T730, T830, T930],
            LEGEND_TEXT.replace("[6쪽]", "[9쪽]"),
            end=7,
        ),
    ],
    ids=[
        "문장 불일치",
        "쪽 범위 밖",
        "모델 부분집합 아님",
        "각주 유형 아님",
        "다른 문서",
        "쪽 표기 불일치",
    ],
)
def test_verify_legend_rejects_unrelated(mutate):
    assert verify_legend(VAL, mutate()) == []


def test_companion_requires_cited_value_chunk_and_question_model():
    assert companion_chunks([], [LEGEND], [T830]) == []  # 인용 없으면 파생 근거도 없다
    assert companion_chunks([OTHER], [LEGEND], [T830]) == []  # 각주 정의 쪽 표기 없는 청크 → 없음
    only930 = chunk(LEGEND.chunk_id, 6, "footnote", [T930, T830], LEGEND_TEXT, end=7)
    assert companion_chunks([VAL], [only930], [T730]) == []  # 질문 모델에 적용되지 않는 범례


def test_footnote_notes_uses_cited_chunk_text_only():
    out = footnote_notes("DCP-T830DW ESAT 속도는 최대 17.0 ipm(흑백), 16.5 ipm(컬러)입니다.", [VAL])
    assert out.endswith("※ 인쇄 속도(ESAT): ISO/IEC 24734 기준.")
    said = "ESAT 17.0 ipm, 16.5 ipm 이며 ISO/IEC 24734 기준입니다."
    assert footnote_notes(said, [VAL]) == said  # 이미 말했으면 덧붙이지 않는다
    unrelated = "다른 값 99 입니다."
    assert footnote_notes(unrelated, [VAL]) == unrelated  # 값이 쓰이지 않았으면 각주도 없다


API = {
    "abstain_message": "없음",
    "document_ids": {"bro_inkjet_t830": "BRO-INKJET-T830"},
    "evidence_fill": False,
}
STORE = {c.chunk_id: c for c in (VAL, LEGEND, OTHER)}


def hit(c, rank):
    return RetrievalHit(
        chunk_id=c.chunk_id,
        rank=rank,
        score=1.0,
        document_id=c.document_id,
        page_start=c.page_start,
        page_end=c.page_end,
        applicable_models=c.applicable_models,
    )


def result(citations):
    return PipelineResult(
        answer="DCP-T830DW ESAT 최대 17.0 ipm 입니다.",
        status=Status.ANSWERED,
        citations=citations,
        retrieval={Stage.HYBRID: [hit(VAL, 1), hit(OTHER, 2)]},
        detected_models=[T830],
    )


def test_to_response_default_off_drops_legend_and_on_adds_verified_companion():
    def foot(doc):
        return [c for c in STORE.values() if c.document_id == doc and c.chunk_type == "footnote"]

    res = result(
        [VAL.chunk_id, LEGEND.chunk_id]
    )  # 범례가 인용에 있어도 최종 hits 에 없으면 버려진다(기존 정책)
    off, dropped = to_response(res, API, STORE.get, foot)
    assert [e.pdf_page for e in off.evidence] == [7] and dropped == 1
    on_cfg = {**API, "companion_footnotes": True}
    on, _ = to_response(result([VAL.chunk_id]), on_cfg, STORE.get, foot)
    assert [e.pdf_page for e in on.evidence] == [7, 6]
    assert "BRO-INKJET-T830#p6#801" in on.retrieved_chunk_ids  # 근거 ⊆ retrieved 규칙 유지
    # 인용이 값 청크가 아니면(관계 없는 쪽만 인용) 범례는 따라오지 않는다
    other, _ = to_response(result([OTHER.chunk_id]), on_cfg, STORE.get, foot)
    assert [e.pdf_page for e in other.evidence] == [5]
    # 임의 청크 인용(최종 hits 밖)은 여전히 버려진다
    far = chunk("bro_inkjet_t830:p0001:0001", 1, "text", [T830], "임의")
    store2 = {**STORE, far.chunk_id: far}
    drop, n = to_response(result([far.chunk_id]), on_cfg, store2.get, foot)
    assert drop.evidence == [] and n == 1


# ───────── 결정론 추론 엔진 ─────────
def fact(model, attr, value, status="stated", section="일반", modes=None, units=None, cids=None):
    return {
        "model": model, "document_id": "bro_inkjet_t830", "pdf_page": 7, "section": section,
        "attribute_normalized": attr.replace(" ", ""), "attribute_raw": attr, "value_raw": value,
        "value_status": status, "unit": units or [], "measurement_mode": modes or [],
        "measurement_standard": [], "footnote_texts": {}, "source_chunk_ids": cids or [f"c:{model}:{attr}"],
        "applicability": {},
    }  # fmt: skip


@pytest.fixture
def store(tmp_path):
    rows = [
        fact(T830, "ScanTo기능", "이미지, OCR, 이메일, 파일"),
        fact(T930, "Scan To기능", "이미지, OCR, 이메일, 파일, USB 메모리"),
        fact(T830, "스캔 속도", "평판 스캐너 : 3.35초 / 4.38초(흑백/컬러)"),
        fact(T930, "스캔 속도", "평판 스캐너 : 3.35초 / 4.38초(흑백/컬러)"),
        fact(T830, "모뎀 속도", "-", status="dash_marked", section="팩스 기능"),
        fact(T930, "모뎀 속도", "14.4kbps", section="팩스 기능"),
        fact(T830, "복사 해상도", "1,200 x 2,400 dpi"),
        fact(T930, "복사 해상도", "1,200 x 2,400 dpi"),
        fact(T830, "인쇄 속도", "최대 16.0 ipm(흑백)", modes=["ESAT"], units=["ipm"]),
        fact(T930, "인쇄 속도", "최대 16.0 ppm(흑백)", modes=["에코"], units=["ppm"]),
        fact(T830, "표준 용지함", "150 매", units=["매"]),
        fact(T830, "수동 급지대", "1 매", units=["매"]),
    ]
    p = tmp_path / "facts.jsonl"
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    return FactStore.load(p)


def run(store, q, models):
    plan = analyze(q, models, store)
    return plan, (evaluate(plan, store) if plan else None)


def test_filter_never_turns_absence_into_false(store):
    plan, v = run(
        store, f"{T830}, {T930} 중 Scan To 기능에 USB 메모리가 포함된 모델은?", [T830, T930]
    )
    assert plan.kind == "filter"
    assert v.result["per_model"] == {
        T830: UNKNOWN,
        T930: TRUE,
    }  # 목록에 없음 = 미기재(UNKNOWN), FALSE 아님
    assert FALSE not in v.result["per_model"].values()


def test_lookup_distinguishes_dash_unknown_and_stated(store):
    plan, v = run(store, f"{T830}와 {T930}의 팩스 모뎀 속도는?", [T830, T930])
    states = {(r["model"]): (r["state"], r["why"]) for r in v.rows}
    assert states[T830] == (UNKNOWN, "dash") and states[T930] == (TRUE, "stated")
    text = render(v, {})
    assert "'-' 로만 표기" in text and "14.4kbps" in text


def test_qualifier_missing_is_unknown_not_false(store):
    plan, v = run(
        store, f"{T830}, {T930} 각각의 ADF 사용 시 스캔 속도는 몇 초인가요?", [T830, T930]
    )
    assert all(r["state"] == UNKNOWN and r["why"].startswith("qualifier_missing") for r in v.rows)


def test_compare_equal_and_non_comparable_conditions(store):
    _, v = run(store, f"{T830}와 {T930}의 복사 해상도가 같은가요?", [T830, T930])
    assert v.result["items"][0]["result"] == TRUE
    _, v2 = run(store, f"{T830}와 {T930} 중 인쇄 속도가 더 빠른 모델은?", [T830, T930])
    assert (
        v2.result["items"][0]["result"] == UNKNOWN
    )  # ESAT(ipm) vs 에코(ppm): 측정 조건이 달라 비교 불가
    _, v3 = run(store, f"{T830}의 표준 용지함과 수동 급지대 중 용량이 더 큰 쪽은?", [T830])
    assert v3.result["items"][0]["winners"] == ["표준용지함"]


def test_fallback_for_out_of_scope_questions(store):
    assert analyze(f"{T830} 팩스 모뎀 속도를 어떻게 설정하나요?", [T830], store) is None  # 절차형
    assert (
        analyze("DCP-T530DW 팩스 모뎀 속도는?", ["DCP-T530DW"], store) is None
    )  # 저장소에 없는 모델
    assert analyze("팩스 모뎀 속도는?", [], store) is None  # 모델 없음
    assert analyze(f"{T830} 에너지 절약 팁은?", [T830], store) is None  # 항목 없음
    assert (
        analyze(f"{T830} 모뎀 속도를 설명서와 브로슈어에서 비교하면?", [T830], store) is None
    )  # 교차 문서


def test_reasoner_adds_only_missing_source_chunks_and_falls_back(store):
    r = Reasoner.__new__(Reasoner)  # 사실 파일 경로 대신 만들어 둔 저장소를 직접 넣는다
    r.facts, r.add_sources, r.max_add = store, True, 2
    r.stats = {"asked": 0, "applied": 0, "fallback": 0}
    lookup = lambda cid: chunk("bro_inkjet_t830:p0007:0999", 7, "table_row", [T830], "원문")  # noqa: E731
    prepared, tr = r.prepare(f"{T830}의 팩스 모뎀 속도는?", [T830], [], [VAL], lookup)
    assert prepared is not None and tr["applicable"]
    assert prepared.hint.lstrip().startswith("[결정론 판단]") and len(prepared.add) <= 2
    none, tr2 = r.prepare("팩스 어떻게 보내나요?", [T830], [], [VAL], lookup)
    assert none is None and tr2["applicable"] is False and r.stats["fallback"] == 1


# ───────── 겹친 줄 제거 (reason.dedupe) ─────────
def test_dedupe_overlap_removes_repeated_lines_per_page_and_keeps_ids():
    from brag.reason.dedupe import dedupe_overlap

    a = chunk(
        "bro_inkjet_t830:p0007:0201",
        7,
        "text",
        [T830],
        "제목 줄입니다\n값 A | 10\n공통 각주 줄입니다",
    )
    b = chunk("bro_inkjet_t830:p0007:0202", 7, "text", [T830], "공통 각주 줄입니다\n값 B | 20")
    dup = chunk("bro_inkjet_t830:p0007:0203", 7, "text", [T830], "제목 줄입니다\n값 A | 10")
    other_page = chunk("bro_inkjet_t830:p0008:0201", 8, "text", [T830], "공통 각주 줄입니다\n값 C")
    out = dedupe_overlap([a, b, dup, other_page])
    assert [c.chunk_id for c in out] == [a.chunk_id, b.chunk_id, other_page.chunk_id]
    assert out[1].text == "값 B | 20"  # 같은 쪽의 앞 근거에 있던 줄만 지운다
    assert out[2].text == other_page.text  # 다른 쪽의 같은 줄은 지우지 않는다
    kept = dedupe_overlap([a, dup], keep_ids={dup.chunk_id})
    assert [c.chunk_id for c in kept] == [
        a.chunk_id,
        dup.chunk_id,
    ]  # 보호 대상은 모두 겹쳐도 남긴다


def test_dedupe_overlap_leaves_table_row_chunks_untouched():
    from brag.reason.dedupe import dedupe_overlap

    r1 = chunk(
        "bro_inkjet_t830:p0007:0225",
        7,
        "table_row",
        [T830],
        "각주 (i): ISO 기준입니다.\nDCP-T830DW | 속도 | 17.0",
    )
    r2 = chunk(
        "bro_inkjet_t830:p0007:0226",
        7,
        "table_row",
        [T930],
        "각주 (i): ISO 기준입니다.\nMFC-T930DW | 속도 | 17.0",
    )
    assert dedupe_overlap([r1, r2]) == [
        r1,
        r2,
    ]  # 같은 쪽 다른 모델 행의 같은 각주 줄을 지우지 않는다
