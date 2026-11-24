"""scripts/add_doc.py (새 공식 PDF 추가 자동화) 의 판단 함수 테스트 — PDF·API 없이."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("add_doc", ROOT / "scripts" / "add_doc.py")
add_doc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(add_doc)

# Day-2 레이저 QSG 표지처럼 범위 밖 모델이 섞인 표지
LASER_COVER = (
    "빠른 설정 가이드\nHL-L2464DW / DCP-L2605DW / DCP-L2600D / DCP-L2640DW /\n"
    "DCP-L2680DW / HL-L2480DW / MFC-L2805DW / MFC-L2885DW / MFC-L2920DW\nD02WJC001-00\nKOR\n버전 0"
)


def test_cover_models_splits_targets_and_outside():
    cover, targets, outside = add_doc.cover_models(LASER_COVER)
    assert targets == ["HL-L2464DW", "DCP-L2605DW", "DCP-L2640DW", "MFC-L2805DW", "MFC-L2885DW"]
    assert {"DCP-L2600D", "HL-L2480DW", "MFC-L2920DW"} <= set(outside)
    assert len(cover) == len(targets) + len(outside)


def test_infer_type_and_series():
    _, targets, _ = add_doc.cover_models(LASER_COVER)
    assert add_doc.infer_type(targets) == "laser_manual"
    assert add_doc.series_models("inkjet_manual") == [
        "DCP-T530DW",
        "DCP-T730DW",
        "DCP-T830DW",
        "DCP-T835DW",
        "MFC-T930DW",
    ]
    with pytest.raises(ValueError, match="계열"):
        add_doc.infer_type(["DCP-T830DW", "MFC-L2805DW"])  # 두 계열 혼합은 스키마로 표현 불가
    with pytest.raises(ValueError, match="계열"):
        add_doc.infer_type([])


def test_detect_version_and_title():
    assert add_doc.detect_version(["x", LASER_COVER]) == "D02WJC001-00 KOR 버전 0"
    assert add_doc.detect_version(["KOR 버전 A"]) == "KOR 버전 A"
    assert add_doc.detect_version(["없음"]) == "확인 필요"
    assert add_doc.guess_title(LASER_COVER, "laser_manual") == "빠른 설정 가이드 (흑백 레이저)"
    assert (
        add_doc.guess_title("온라인 사용자 설명서", "inkjet_manual")
        == "온라인 사용자 설명서 (잉크젯)"
    )


def test_default_ids_follow_notice_rule():
    """공지 규칙: 응답 ID = 파일명에서 .pdf 를 뺀 값."""
    assert add_doc.default_ids("QSG-LASER-CVL2480.pdf") == (
        "qsg_laser_cvl2480",
        "QSG-LASER-CVL2480",
    )


def _entry(**over):
    base = {"document_id": "new_doc", "sha256": "f" * 64, "file_name": "NEW.pdf"}
    return {**base, **over}


def test_add_manifest_entry_rejects_duplicates():
    manifest = json.loads((ROOT / "data" / "manifest.json").read_text(encoding="utf-8"))
    out = add_doc.add_manifest_entry(manifest, _entry())
    assert (
        out["documents"][-1]["document_id"] == "new_doc"
        and len(out["documents"]) == len(manifest["documents"]) + 1
    )
    assert len(manifest["documents"]) == len(out["documents"]) - 1  # 원본은 바꾸지 않는다
    first = manifest["documents"][0]
    for dup in (
        _entry(document_id=first["document_id"]),
        _entry(sha256=first["sha256"]),
        _entry(file_name=first["file_name"]),
    ):
        with pytest.raises(ValueError, match="이미"):
            add_doc.add_manifest_entry(manifest, dup)


def test_add_document_id_inserts_at_block_end_and_keeps_rest():
    text = (ROOT / "configs" / "base.yaml").read_text(encoding="utf-8")
    out = add_doc.add_document_id(text, "new_doc", "NEW-DOC")
    assert out.count("    new_doc: NEW-DOC") == 1
    assert out.replace("    new_doc: NEW-DOC\n", "", 1) == text  # 다른 줄은 그대로
    import yaml

    assert yaml.safe_load(out)["api"]["document_ids"]["new_doc"] == "NEW-DOC"
    with pytest.raises(ValueError, match="이미 있는 키"):
        add_doc.add_document_id(out, "new_doc", "OTHER")
    with pytest.raises(ValueError, match="이미 있는 응답 ID"):
        add_doc.add_document_id(text, "other_doc", "QSG-LASER-CVL2480")


def test_page_model_notes_flags_partial_model_pages():
    models = add_doc.series_models("inkjet_manual")
    pages = [
        "DCP-T530DW / DCP-T730DW / DCP-T830DW / DCP-T835DW / MFC-T930DW 공통",
        "전화선 코드 연결 (MFC-T930DW / MFC-T935DW)",
        "모델 언급 없음",
    ]
    notes = add_doc.page_model_notes(pages, models)
    assert len(notes) == 1 and notes[0].startswith("p2:") and "MFC-T930DW" in notes[0]


def test_symbol_suspects_detects_button_glyph_letters():
    pages = ["[메뉴]를 누르고 a 또는 b를 눌러 [기기 정보]를 선택", "정상 문장 A4 용지", "깨짐�"]
    out = add_doc.symbol_suspects(pages)
    assert [o.split(":")[0] for o in out] == ["p1", "p3"]


def test_check_prefix():
    add_doc.check_prefix(b"a\nb\n", b"a\nb\nc\n")
    with pytest.raises(ValueError, match="기존 청크가 바뀌었습니다"):
        add_doc.check_prefix(b"a\nb\n", b"a\nX\nc\n")


def test_pr_body_lists_review_items():
    entry = {
        "file_name": "NEW.pdf",
        "document_id": "new_doc",
        "pages": 2,
        "document_type": "laser_manual",
        "sha256": "f" * 64,
        "models": add_doc.series_models("laser_manual"),
        "title": "빠른 설정 가이드 (흑백 레이저)",
        "version": "KOR 버전 0",
        "source_url": "https://example.invalid/new.pdf",
    }
    body = add_doc.pr_body(entry, "NEW", 2, "a" * 64, "색인", ["HL-L2480DW"], ["p2: x"], [])
    assert "HL-L2480DW" in body and "p2: x" in body and "make release-data" in body
    assert "추출 품질" in body and "- 없음" in body
