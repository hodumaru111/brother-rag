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
    "DCP-L2680DW / HL-L2480DW / MFC-L2805DW / MFC-L2885DW / MFC-L2880DWXL / MFC-L2920DW\nD02WJC001-00\nKOR\n버전 0"
)


def test_cover_models_splits_targets_and_outside():
    cover, targets, outside = add_doc.cover_models(LASER_COVER)
    assert targets == ["HL-L2464DW", "DCP-L2605DW", "DCP-L2640DW", "MFC-L2805DW", "MFC-L2885DW"]
    assert {"DCP-L2600D", "HL-L2480DW", "MFC-L2920DW", "MFC-L2880DWXL"} <= set(
        outside
    )  # 접미사 XL 유지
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
    pages = [
        "[메뉴]를 누르고 a 또는 b를 눌러 [기기 정보]를 선택",
        "정상 문장 A4 용지",
        "깨짐\ufffd",
        "2.\n 또는 을 눌러 [Set up using LCD]을 선택",  # 기호가 빠지고 조사만 남음 (QSG p3 유형)
    ]
    out = add_doc.symbol_suspects(pages)
    assert [o.split(":")[0] for o in out] == ["p1", "p3", "p4"] and "기호 누락" in out[2]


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


# ───────────── 모델 태깅: 표지에서 확인된 대상 모델만 (Codex 리뷰 #2) ─────────────
def test_resolve_models_uses_cover_targets_only():
    _, targets, _ = add_doc.cover_models(LASER_COVER)
    assert add_doc.resolve_models("laser_manual", targets, None) == targets


def test_resolve_models_blocks_sibling_only_document():
    """--type 만 주고 표지에 그 계열 대상 모델이 없으면(형제 모델 전용 문서) 계열 5개로 넓히지 않고 멈춘다."""
    _, targets, _ = add_doc.cover_models("HL-L2480DW / MFC-L2920DW 빠른 설정 가이드")
    assert targets == []
    with pytest.raises(ValueError, match="대상 모델이 없습니다"):
        add_doc.resolve_models("laser_manual", targets, None)


def test_resolve_models_explicit_must_be_same_series():
    assert add_doc.resolve_models("laser_manual", [], ["MFC-L2805DW", "HL-L2464DW"]) == [
        "HL-L2464DW",
        "MFC-L2805DW",
    ]
    with pytest.raises(ValueError, match="계열"):
        add_doc.resolve_models("laser_manual", [], ["DCP-T830DW"])
    with pytest.raises(ValueError, match="계열"):
        add_doc.resolve_models("laser_manual", [], ["HL-L2480DW"])  # 범위 밖


# ───────────── 색인 설치·롤백 (Codex 리뷰 #1) ─────────────
def _mkindex(path: Path, tag: str) -> None:
    path.mkdir(parents=True)
    (path / "index_meta.json").write_text(tag, encoding="utf-8")


def _tag(path: Path) -> str:
    return (path / "index_meta.json").read_text(encoding="utf-8")


def test_index_install_commit_moves_old_to_prev(tmp_path):
    index = tmp_path / "index"
    _mkindex(index, "old")
    _mkindex(tmp_path / "index.prev", "older")
    inst = add_doc.IndexInstall(index, "t1")
    _mkindex(inst.new_dir, "new")
    inst.install()
    assert (
        _tag(index) == "new" and _tag(tmp_path / "index.prev") == "older"
    )  # 확정 전에는 .prev 유지
    inst.commit()
    assert _tag(index) == "new" and _tag(tmp_path / "index.prev") == "old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["index", "index.prev"]


def test_index_install_rollback_after_install_restores_old(tmp_path):
    index = tmp_path / "index"
    _mkindex(index, "old")
    inst = add_doc.IndexInstall(index, "t2")
    _mkindex(inst.new_dir, "new")
    inst.install()
    inst.rollback()  # 설치 뒤 검증 실패
    assert _tag(index) == "old" and sorted(p.name for p in tmp_path.iterdir()) == ["index"]


def test_index_install_rollback_when_new_rename_fails(tmp_path):
    """기존 색인을 옮긴 뒤 새 색인 설치가 실패해도 기존 색인이 돌아온다."""
    index = tmp_path / "index"
    _mkindex(index, "old")
    inst = add_doc.IndexInstall(
        index, "t3"
    )  # new_dir 을 만들지 않아 install 의 두 번째 rename 이 실패
    with pytest.raises(OSError):
        inst.install()
    assert inst.moved_old and not inst.installed
    inst.rollback()
    assert _tag(index) == "old" and sorted(p.name for p in tmp_path.iterdir()) == ["index"]


def test_index_install_never_touches_other_runs_temp_dirs(tmp_path):
    index = tmp_path / "index"
    _mkindex(index, "old")
    _mkindex(tmp_path / "index.new-other", "someone else")  # 이전 실행이 남긴 폴더
    inst = add_doc.IndexInstall(index, "t4")
    _mkindex(inst.new_dir, "new")
    inst.rollback()  # 빌드 후 설치 전에 실패
    assert _tag(tmp_path / "index.new-other") == "someone else" and _tag(index) == "old"


def test_index_install_when_no_index_existed(tmp_path):
    index = tmp_path / "index"
    inst = add_doc.IndexInstall(index, "t5")
    _mkindex(inst.new_dir, "new")
    inst.install()
    inst.rollback()
    assert not index.exists() and list(tmp_path.iterdir()) == []


def test_restore_file_removes_only_new_file(tmp_path):
    f = tmp_path / "chunks.jsonl"
    f.write_bytes(b"new")
    add_doc.restore_file(f, None)  # 원래 없던 파일
    assert not f.exists()
    f.write_bytes(b"new")
    add_doc.restore_file(f, b"old")
    assert f.read_bytes() == b"old"


def _prepare_finalize(tmp_path, stamp):
    """활성 색인 old → new 로 설치한 상태 + 직전 .prev 쌍(older)이 있는 상태."""
    index = tmp_path / "index"
    _mkindex(index, "old")
    _mkindex(tmp_path / "index.prev", "older")
    (tmp_path / "chunks.prev.jsonl").write_bytes(b"older chunks")
    inst = add_doc.IndexInstall(index, stamp)
    _mkindex(inst.new_dir, "new")
    inst.install()
    reuse = tmp_path / f"chunks.reuse-{stamp}.jsonl"
    reuse.write_bytes(b"old chunks")
    return index, inst, reuse


def test_finalize_last_rename_failure_keeps_previous_backup_pair(tmp_path, monkeypatch):
    """마지막 rename(이전 색인 → index.prev)이 실패해도 직전 .prev 쌍과 되돌릴 상태를 모두 보존한다 (Codex 리뷰)."""
    index, inst, reuse = _prepare_finalize(tmp_path, "t6")
    real = Path.rename

    def flaky(self, target):
        if self == inst.old_tmp:
            raise OSError("rename 실패 흉내")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", flaky)
    with pytest.raises(OSError):
        add_doc.finalize(inst, reuse, tmp_path / "chunks.prev.jsonl", had_chunks=True)
    monkeypatch.setattr(Path, "rename", real)
    assert (tmp_path / "chunks.prev.jsonl").read_bytes() == b"older chunks"
    assert _tag(tmp_path / "index.prev") == "older"
    assert reuse.read_bytes() == b"old chunks"  # 다음 시도·롤백에 쓸 수 있게 제자리
    assert inst.moved_old and inst.installed
    inst.rollback()
    assert _tag(index) == "old" and _tag(tmp_path / "index.prev") == "older"
    assert not any(
        p.name.startswith(("index.prev.bak", "chunks.prev.bak")) for p in tmp_path.iterdir()
    )


def test_finalize_success_replaces_previous_backup_pair(tmp_path):
    index, inst, reuse = _prepare_finalize(tmp_path, "t7")
    add_doc.finalize(inst, reuse, tmp_path / "chunks.prev.jsonl", had_chunks=True)
    assert (tmp_path / "chunks.prev.jsonl").read_bytes() == b"old chunks" and not reuse.exists()
    assert _tag(index) == "new" and _tag(tmp_path / "index.prev") == "old" and not inst.moved_old
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "chunks.prev.jsonl",
        "index",
        "index.prev",
    ]


def test_forbidden_check_blocks_derived_index_copies():
    spec = importlib.util.spec_from_file_location(
        "cff", ROOT / "scripts" / "check_forbidden_files.py"
    )
    cff = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cff)
    bad = [
        "data/index.prev/index_meta.json",
        "data/index.new-20261124-1/vector_batch_0000.json",
        "data/index.old-x/a.json",
        "data/.vector-build-abc/b.json",
        "data/processed/chunks.reuse-1.jsonl",
    ]
    errors = cff.check(bad)
    assert all(any(e.startswith(p) for e in errors) for p in bad)
    assert not cff.check(["data/index/README.md", "scripts/add_doc.py"])


# ───────────── #93 A 리뷰 반영 ─────────────
def test_decide_type_blocks_mixed_series_even_with_type():
    """표지에 두 계열이 있으면 --type 을 줘도 멈춘다 (스키마로 표현 불가, #50 범위 제한)."""
    _, targets, _ = add_doc.cover_models("DCP-T830DW / MFC-L2805DW 공통 안내")
    for requested in (None, "inkjet_manual", "laser_manual"):
        with pytest.raises(ValueError, match="두 계열"):
            add_doc.decide_type(targets, requested)


def test_decide_type_rejects_type_conflicting_with_cover():
    _, targets, _ = add_doc.cover_models(LASER_COVER)
    assert add_doc.decide_type(targets, None) == "laser_manual"
    assert add_doc.decide_type(targets, "laser_manual") == "laser_manual"
    with pytest.raises(ValueError, match="다릅니다"):
        add_doc.decide_type(targets, "inkjet_manual")


def test_finalize_without_index_change_keeps_previous_pair(tmp_path):
    """--skip-index 경로: 색인이 바뀌지 않았으므로 .prev 청크·색인 쌍을 그대로 둔다 (서로 다른 세대 방지)."""
    index = tmp_path / "index"
    _mkindex(index, "active")
    _mkindex(tmp_path / "index.prev", "older")
    (tmp_path / "chunks.prev.jsonl").write_bytes(b"older chunks")
    inst = add_doc.IndexInstall(index, "t8")  # 새 색인을 만들지도 설치하지도 않음
    reuse = tmp_path / "chunks.reuse-t8.jsonl"
    reuse.write_bytes(b"old chunks")
    add_doc.finalize(inst, reuse, tmp_path / "chunks.prev.jsonl", had_chunks=False)
    assert (tmp_path / "chunks.prev.jsonl").read_bytes() == b"older chunks"
    assert _tag(tmp_path / "index.prev") == "older" and _tag(index) == "active"


def test_finalize_cleanup_failure_is_not_fatal(tmp_path, monkeypatch, capsys):
    """확정 뒤 보관본 정리가 실패해도 예외를 올리지 않는다 (올리면 호출자가 확정된 색인을 지운다)."""
    index, inst, reuse = _prepare_finalize(tmp_path, "t9")

    def boom(path, *a, **k):
        raise OSError("정리 실패 흉내")

    monkeypatch.setattr(add_doc.shutil, "rmtree", boom)
    add_doc.finalize(inst, reuse, tmp_path / "chunks.prev.jsonl", had_chunks=True)
    assert _tag(index) == "new" and _tag(tmp_path / "index.prev") == "old" and not inst.moved_old
    assert "보관본 정리 실패" in capsys.readouterr().err


def test_pr_body_marks_flags_as_candidates_and_shows_model_exception():
    entry = {
        "file_name": "NEW.pdf",
        "document_id": "new_doc",
        "pages": 2,
        "document_type": "laser_manual",
        "sha256": "f" * 64,
        "models": ["HL-L2464DW", "MFC-L2805DW"],
        "title": "t",
        "version": "v",
        "source_url": "u",
    }
    exc = {
        "models": ["HL-L2464DW", "MFC-L2805DW"],
        "cover_targets": ["MFC-L2805DW"],
        "added": ["HL-L2464DW"],
        "dropped": [],
        "evidence": "p3: 적용 모델 표",
    }
    body = add_doc.pr_body(
        entry, "NEW", 2, "a" * 64, "색인", [], [], [], model_exception=exc, index_meta_sha="b" * 64
    )
    assert "후보 플래그" in body and "대체하지 않는다" in body
    assert "표지보다 넓힘: HL-L2464DW" in body and "p3: 적용 모델 표" in body
    assert "b" * 64 in body
