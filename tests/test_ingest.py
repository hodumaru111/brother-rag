"""A v0 페이지 단위 청킹 (brag.ingest.pipeline) 테스트.

원본 설명서 PDF는 저장소에 없으므로 pymupdf로 만든 작은 합성 PDF를 쓴다.
pymupdf 는 `ingest` extra 라서 설치되어 있지 않으면 건너뛴다.
"""

import hashlib
import json
from pathlib import Path

import pytest

pymupdf = pytest.importorskip("pymupdf")

from brag.ingest import pipeline  # noqa: E402
from brag.schemas import Chunk  # noqa: E402


def _make_pdf(path: Path, pages: list[str]) -> None:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    doc.save(path)
    doc.close()


def _document(raw_dir: Path, pages: int, **override) -> dict:
    pdf = raw_dir / "laser_ko.pdf"
    doc = {
        "document_id": "laser_ko",
        "document_type": "laser_manual",
        "title": "테스트 설명서",
        "source_url": "https://example.com/manual.pdf",
        "version": "KOR 버전 0",
        "pages": pages,
        "models": ["MFC-L2805DW", "HL-L2464DW"],
        "file_name": "laser_ko.pdf",
        "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
        "collected_at": "2026-11-20T11:33:22.932079+09:00",
    }
    doc.update(override)
    return doc


def test_page_chunks_use_one_based_pdf_pages(tmp_path):
    _make_pdf(tmp_path / "laser_ko.pdf", ["first page", "second page", "third page"])
    chunks, empty = pipeline.create_chunks(_document(tmp_path, 3), tmp_path)

    assert empty == []
    assert [c.chunk_id for c in chunks] == [
        "laser_ko:p0001:0001",
        "laser_ko:p0002:0001",
        "laser_ko:p0003:0001",
    ]
    assert [(c.page_start, c.page_end) for c in chunks] == [(1, 1), (2, 2), (3, 3)]
    assert all(c.model_tag_source == "document" for c in chunks)
    assert chunks[1].text == "second page"
    assert chunks[0].applicable_models == ["MFC-L2805DW", "HL-L2464DW"]


def test_empty_page_is_reported_and_skipped(tmp_path):
    _make_pdf(tmp_path / "laser_ko.pdf", ["text", "", "text"])
    chunks, empty = pipeline.create_chunks(_document(tmp_path, 3), tmp_path)

    assert empty == [2]
    assert [c.page_start for c in chunks] == [1, 3]  # 건너뛴 페이지의 번호는 유지


def test_sha256_mismatch_stops(tmp_path):
    _make_pdf(tmp_path / "laser_ko.pdf", ["text"])
    with pytest.raises(ValueError, match="SHA-256"):
        pipeline.create_chunks(_document(tmp_path, 1, sha256="0" * 64), tmp_path)


def test_page_count_mismatch_stops(tmp_path):
    _make_pdf(tmp_path / "laser_ko.pdf", ["text"])
    with pytest.raises(ValueError, match="Page count"):
        pipeline.create_chunks(_document(tmp_path, 2), tmp_path)


@pytest.mark.parametrize("field", ["source_url", "collected_at"])
def test_missing_provenance_stops(tmp_path, field):
    _make_pdf(tmp_path / "laser_ko.pdf", ["text"])
    with pytest.raises(ValueError, match=field):
        pipeline.create_chunks(_document(tmp_path, 1, **{field: ""}), tmp_path)


def test_missing_pdf_stops(tmp_path):
    with pytest.raises(FileNotFoundError):
        pipeline.create_chunks(
            {"document_id": "laser_ko", "file_name": "nope.pdf"},
            tmp_path,
        )


def test_clean_text_removes_control_chars_only():
    assert pipeline.clean_text("a\x02b\x14\nc\td\x00 \n") == "ab\nc\td"
    assert pipeline.clean_text("• 한글 ABC 123") == "• 한글 ABC 123"


def test_main_writes_lf_jsonl_that_validates_and_is_deterministic(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    _make_pdf(raw / "laser_ko.pdf", ["alpha", "beta"])
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps({"documents": [_document(raw, 2)]}, ensure_ascii=False), encoding="utf-8"
    )
    out1, out2 = tmp_path / "a" / "chunks.jsonl", tmp_path / "b" / "chunks.jsonl"

    for out in (out1, out2):
        pipeline.main(["--manifest", str(manifest), "--raw-dir", str(raw), "--output", str(out)])

    data = out1.read_bytes()
    assert b"\r" not in data  # Windows 에서도 LF
    assert data == out2.read_bytes()  # 같은 입력 -> 같은 바이트
    rows = [Chunk.model_validate_json(line) for line in data.decode("utf-8").splitlines()]
    assert len(rows) == 2
    assert not list(out1.parent.glob("*.tmp"))  # 임시 파일이 남지 않음


def test_sections_by_page_uses_toc_hierarchy():
    toc = [
        [1, "온라인 사용자 설명서", 1],
        [2, "인쇄", 2],
        [3, "컴퓨터에서 인쇄", 2],
        [4, "양면 인쇄", 4],
        [3, "스캔", 6],
    ]
    result = pipeline.sections_by_page(toc, 7)

    assert result[1] == ("온라인 사용자 설명서", None)
    assert result[2] == ("컴퓨터에서 인쇄", "Home > 인쇄 > 컴퓨터에서 인쇄")
    assert result[3] == result[2]  # 같은 절이 이어지는 페이지
    assert result[4] == ("양면 인쇄", "Home > 인쇄 > 컴퓨터에서 인쇄 > 양면 인쇄")
    assert result[6] == ("스캔", "Home > 인쇄 > 스캔")  # 같은 level 은 형제로 교체
    assert result[7] == result[6]


def test_sections_by_page_without_toc_has_no_sections():
    assert pipeline.sections_by_page([], 3) == {}


def test_chunks_get_section_from_pdf_bookmarks_without_changing_boundaries(tmp_path):
    pdf_path = tmp_path / "laser_ko.pdf"
    doc = pymupdf.open()
    for text in ("cover", "print chapter", "print detail"):
        doc.new_page().insert_text((72, 72), text)
    doc.set_toc([[1, "설명서", 1], [2, "인쇄", 2], [3, "인쇄 상세", 3]])
    doc.save(pdf_path)
    doc.close()

    chunks, _ = pipeline.create_chunks(_document(tmp_path, 3), tmp_path)

    assert [c.chunk_id for c in chunks] == [
        "laser_ko:p0001:0001",
        "laser_ko:p0002:0001",
        "laser_ko:p0003:0001",
    ]
    assert [c.section for c in chunks] == ["설명서", "인쇄", "인쇄 상세"]
    assert chunks[2].section_path == "Home > 인쇄 > 인쇄 상세"
    assert chunks[0].section_path is None
