"""scripts/verify_handoff.py (A -> B/C 인수인계 검증) 테스트. 합성 PDF 사용, pymupdf 없으면 건너뜀."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

pymupdf = pytest.importorskip("pymupdf")

from brag.ingest import pipeline  # noqa: E402

SPEC = importlib.util.spec_from_file_location(
    "verify_handoff", Path(__file__).resolve().parents[1] / "scripts" / "verify_handoff.py"
)
verify_handoff = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_handoff)


def _setup(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    doc = pymupdf.open()
    for text in ("one", "two"):
        doc.new_page().insert_text((72, 72), text)
    doc.save(raw / "laser_ko.pdf")
    doc.close()
    manifest = {
        "documents": [
            {
                "document_id": "laser_ko",
                "document_type": "laser_manual",
                "title": "t",
                "source_url": "https://example.com/m.pdf",
                "version": "v0",
                "pages": 2,
                "models": ["MFC-L2805DW"],
                "file_name": "laser_ko.pdf",
                "sha256": hashlib.sha256((raw / "laser_ko.pdf").read_bytes()).hexdigest(),
                "size_bytes": (raw / "laser_ko.pdf").stat().st_size,
                "collected_at": "2026-11-20T11:33:22+09:00",
            }
        ]
    }
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    chunks_path = tmp_path / "chunks.jsonl"
    pipeline.main(
        ["--manifest", str(manifest_path), "--raw-dir", str(raw), "--output", str(chunks_path)]
    )
    eval_path = tmp_path / "eval.jsonl"
    item = {
        "qid": "X-1",
        "question": "q",
        "category": "spec",
        "target_models": ["MFC-L2805DW"],
        "answerable": True,
        "key_facts": ["f"],
        "gold_evidence": [{"document_id": "laser_ko", "page": 2}],
        "source": "team",
    }
    eval_path.write_text(json.dumps(item) + "\n", encoding="utf-8")
    return (
        [
            "--manifest",
            str(manifest_path),
            "--raw-dir",
            str(raw),
            "--chunks",
            str(chunks_path),
            "--eval",
            str(eval_path),
        ],
        chunks_path,
        eval_path,
    )


def test_handoff_passes_for_consistent_files(tmp_path):
    args, _, _ = _setup(tmp_path)
    assert verify_handoff.main(args) == 0


def test_handoff_fails_when_gold_page_has_no_chunk(tmp_path):
    args, _, eval_path = _setup(tmp_path)
    eval_path.write_text(
        eval_path.read_text(encoding="utf-8").replace('"page": 2', '"page": 9'), encoding="utf-8"
    )
    assert verify_handoff.main(args) == 1


def test_handoff_fails_on_crlf_and_duplicate_ids(tmp_path):
    args, chunks_path, _ = _setup(tmp_path)
    lines = chunks_path.read_text(encoding="utf-8").splitlines()
    chunks_path.write_bytes(("\r\n".join([*lines, lines[0]]) + "\r\n").encode("utf-8"))
    assert verify_handoff.main(args) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("empty", "청크가 0개"),
        ("missing_page", "누락 페이지"),
        (
            {"document_id": "unregistered", "chunk_id": "unregistered:p0001:0001"},
            "manifest 미등록 문서",
        ),
        ({"chunk_id": "laser_ko:other:p0001:0001"}, "chunk_id와 문서·시작 페이지 불일치"),
        ({"chunk_id": "laser_ko:p0009:0001"}, "chunk_id와 문서·시작 페이지 불일치"),
        ({"page_end": 9}, "범위 밖 페이지"),
    ],
)
def test_handoff_rejects_invalid_chunk_coverage_or_identity(tmp_path, capsys, change, message):
    args, chunks_path, eval_path = _setup(tmp_path)
    # 청크 자체의 오류로 실패해야 한다. 정답 페이지 검사는 이 테스트에서 생략한다.
    eval_path.unlink()
    rows = [json.loads(line) for line in chunks_path.read_text(encoding="utf-8").splitlines()]
    if change == "empty":
        rows = []
    elif change == "missing_page":
        rows = rows[1:]
    else:
        rows[0].update(change)
    chunks_path.write_bytes("".join(json.dumps(row) + "\n" for row in rows).encode("utf-8"))

    assert verify_handoff.main(args) == 1
    assert message in capsys.readouterr().out
