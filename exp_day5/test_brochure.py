"""브로슈어 사실 저장소 검증. PDF 가 없으면(.cache/day5/raw) 원본 의존 테스트는 건너뛴다.

오라클: 14쪽을 렌더링해 사람이 눈으로 읽은 값(2026-11-26 Claude 육안 검수 기록 docs/DAY5_BROCHURE_PAGE_REVIEW.md).
추출기 코드와 독립이라서, 추출기가 열 귀속을 잘못하면 여기서 깨진다.
실행: PYTHONPATH=".;src" python -m pytest exp_day5 -q
"""

from __future__ import annotations

from pathlib import Path

import pytest

from exp_day5.chunks import compare_groups
from exp_day5.facts import DOCS, build_spec_facts, clean_label, parse_value

RAW = Path(__file__).resolve().parents[1] / ".cache" / "day5" / "raw"
needs_pdf = pytest.mark.skipif(
    not all((RAW / c["file_name"]).exists() for c in DOCS.values()), reason="공식 브로슈어 PDF 없음"
)


@pytest.fixture(scope="module")
def facts():
    out = []
    for doc, cfg in DOCS.items():
        f, _ = build_spec_facts(RAW / cfg["file_name"], doc)
        out += f
    return out


def get(facts, model, label_part, page=None, mode=None):
    ok = (
        (lambda a: a == label_part[1:])
        if label_part.startswith("=")
        else (lambda a: label_part in a)
    )  # '=' 접두: 정확히 일치
    hits = [f for f in facts if f["model"] == model and ok(f["attribute_raw"])
            and (page is None or f["pdf_page"] == page) and (mode is None or mode in f["measurement_mode"])]  # fmt: skip
    assert len(hits) == 1, (model, label_part, [h["attribute_raw"] for h in hits])
    return hits[0]


# ───────── 순수 함수 ─────────
def test_parse_value_keeps_qualifier_and_mode():
    n = parse_value("최대 16.0 ipm(흑백) 및 15.5 ipm(컬러)", [])
    assert n["leading_qualifier"] == "최대"
    assert [(i["mode"], i["value"], i["unit"]) for i in n["items"]] == [
        ("흑백", 16.0, "ipm"),
        ("컬러", 15.5, "ipm"),
    ]


def test_parse_value_per_paper_only_when_label_has_pair():
    assert parse_value("최대 34/36 ppm", ["A4/Letter"])["items"][1]["paper"] == "Letter"
    assert parse_value("최대 34/36 ppm", []) is None  # 라벨 근거 없이 용지로 나누지 않는다


def test_parse_value_unsure_is_none():
    assert parse_value("-", []) is None
    assert parse_value("광학: 최대 1,200 x 2,400 dpi 확장: 최대 19,200 x 19,200 dpi", []) is None


def test_clean_label_splits_mode_paper_condition():
    base, lab = clean_label("복사 속도 (ESAT/sESAT)")
    assert base == "복사 속도" and lab["mode"] == ["ESAT/sESAT"]
    base, lab = clean_label("용지함 용량 (수동 급지대)")
    assert lab["cond"] == ["수동 급지대"] and not lab["mode"]
    assert clean_label("인쇄 속도 (A4/Letter)")[1]["paper"] == ["A4/Letter"]


def _f(model, attr, mode=(), std=(), cond=(), paper=(), page=6):
    return {"document_id": "d", "section": "s", "attribute_normalized": attr, "measurement_mode": list(mode),
            "measurement_standard": list(std), "condition": list(cond), "paper_size_label": list(paper),
            "table_id": "t", "model": model, "pdf_page": page, "row_id": "r"}  # fmt: skip


def test_compare_groups_requires_same_conditions():
    a = [_f("A", "x", std=["ISO/IEC 24734"]), _f("B", "x", std=["ISO/IEC 24734"])]
    assert len(compare_groups(a)) == 1
    b = [_f("A", "x", std=["ISO/IEC 24734"]), _f("B", "x", std=["ISO/IEC 24735"])]
    assert compare_groups(b) == []  # 측정 기준이 다르면 같은 비교로 묶지 않는다
    c = [_f("A", "x", cond=["수동 급지대"]), _f("B", "x", cond=["다목적 용지함"])]
    assert compare_groups(c) == []


# ───────── 원본 PDF 의존 ─────────
@needs_pdf
def test_only_target_models_and_no_leak(facts):
    models = {f["model"] for f in facts}
    assert models == {"DCP-T730DW", "DCP-T830DW", "MFC-T930DW", "MFC-L2805DW"}
    # 원문 값 자체가 모델을 언급하는 칸(잉크 병 추가 제공 문장)은 예외 — 값에 범위 밖 모델의 '열 값'이 섞이지 않았는지 본다
    blob = " ".join(f["value_raw"] for f in facts if "블랙 1병 추가 제공" not in f["value_raw"])
    for forbidden in ("DCP-T236", "DCP-T436W", "DCP-T536DW", "MFC-T935DW", "HL-L2400D"):
        assert forbidden not in blob


@needs_pdf
def test_inkjet_p6_t730dw_column_oracle(facts):
    g = lambda lab, **k: get(facts, "DCP-T730DW", lab, page=6, **k)["value_raw"]  # noqa: E731
    assert g("=메모리") == "128MB"  # T236 은 64MB — 병합 셀 오귀속이면 여기서 깨진다
    assert g("=디스플레이") == "한 줄 LCD(영문 16자)"
    assert g("기기 색상") == "블랙"
    assert g("인쇄 속도 (ESAT)") == "최대 16.0 ipm(흑백) 및 15.5 ipm(컬러)"
    assert g("인쇄 속도 (에코") == "최대 27.0 ppm(흑백) 및 23.0 ppm(컬러)"
    assert (
        g("인쇄 해상도") == "최대 1,200 x 6,000 dpi"
    )  # (Windows)/(Mac) 구분은 T236~T536DW 열의 값
    assert g("양면 인쇄") == "자동(A4/LTR (일부 용지 크기 불가))"
    assert g("복사 속도 (ESAT") == "최대 11.0 ipm(흑백) 및 8.0 ipm(컬러)"
    assert g("자동 문서 급지대") == "최대 20매(80g/m²)"
    assert g("제품 크기") == "390mm x 343mm x 182.5mm (8.6kg)"  # 7.2kg 은 DCP-T536DW 열
    assert "ADF: 최대 1,200 x 600 dpi" in g("스캔 해상도")


@needs_pdf
def test_inkjet_p6_footnote_conditions(facts):
    f = get(facts, "DCP-T730DW", "복사 속도 (ESAT", page=6)
    assert f["footnote_ids"] == ["(iv)"] and f["measurement_standard"] == ["ISO/IEC 24735"]
    assert "있는 모델" in f["footnote_texts"]["(iv)"]
    e = get(facts, "DCP-T730DW", "인쇄 속도 (ESAT)", page=6)
    assert e["measurement_standard"] == ["ISO/IEC 24734"] and e["measurement_mode"] == ["ESAT"]


@needs_pdf
def test_inkjet_p7_shared_column_and_cross_page_footnotes(facts):
    t830 = get(facts, "DCP-T830DW", "제품 크기", page=7)["value_raw"]
    t930 = get(facts, "MFC-T930DW", "제품 크기", page=7)["value_raw"]
    assert t830 == "435mm x 418mm x 180mm (9.6kg)" and t930 == "435mm x 418mm x 180mm (9.7kg)"
    assert get(facts, "MFC-T930DW", "모뎀 속도")["value_raw"] == "14.4kbps"
    assert get(facts, "DCP-T830DW", "모뎀 속도")["value_raw"] == "-"
    assert get(facts, "DCP-T830DW", "=디스플레이")["value_raw"] == "한 줄 LCD(영문 16자)"
    assert get(facts, "MFC-T930DW", "=디스플레이")["value_raw"] == '1.8" 컬러 LCD(한글)'
    # 7쪽 값의 각주 정의는 6쪽 범례 → 쪽 추적이 두 쪽을 가리켜야 한다
    esat = get(facts, "DCP-T830DW", "인쇄 속도(ESAT)", page=7)
    assert esat["footnote_source_pages"] == [6] and esat["measurement_standard"] == [
        "ISO/IEC 24734"
    ]
    assert not any(f["footnote_unresolved"] for f in facts)


@needs_pdf
def test_laser_p5_column_oracle(facts):
    g = lambda lab: get(facts, "MFC-L2805DW", lab)["value_raw"]  # noqa: E731
    assert g("=메모리") == "256 MB"  # HL-L2400D 는 64 MB
    assert g("=무게") == "11.6 kg"  # HL-L2400D 7.1 kg
    assert g("출력 용지함") == "120 매"  # HL-L2400D 150 매
    assert g("=디스플레이") == "10글자 2줄 백라이트 LCD (한글 지원)"
    assert g("인쇄 속도 (A4/Letter)") == "최대 34/36 ppm"
    assert g("전력 소비량") == "약 470 W / 43 W"
    assert g("소음 수준") == "LpAm = 49 dB(A) / 44 dB(A)"
    assert "이더넷" in g("인터페이스")  # HL-L2400D 는 USB 만
    assert get(facts, "MFC-L2805DW", "스캔 속도")["footnote_ids"] == ["i"]
    assert get(facts, "MFC-L2805DW", "소음 수준")["footnote_texts"]["ii"] == "ISO7779 기준"
    assert get(facts, "MFC-L2805DW", "인쇄 해상도")["applicability"]["type"] == "merged_or_shared"


@needs_pdf
def test_dash_is_kept_as_marked_not_converted_to_unsupported(facts):
    dashes = [f for f in facts if f["value_status"] == "dash_marked"]
    assert dashes, "대시 표기 칸이 있어야 한다"
    for f in dashes:
        assert f["value_raw"] in ("-", "―") and f["value_normalized"] is None
    assert not any("미지원" in f["value_raw"] for f in dashes)


@needs_pdf
def test_fact_ids_unique_and_provenance_complete(facts):
    ids = [f["fact_id"] for f in facts]
    assert len(ids) == len(set(ids))
    for f in facts:
        assert (
            f["pdf_page"] >= 1 and f["source_bbox"] and f["extraction_method"] == "vector_grid_v1"
        )
        assert f["response_document_id"] in ("BRO-INKJET-T830", "BRO-LASER-L2805")
