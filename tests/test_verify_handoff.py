"""scripts/verify_handoff.py (A -> B/C 인수인계 검증) 테스트. 합성 PDF 사용, pymupdf 없으면 건너뜀.

정상 데이터(v0·v1)는 통과하고, 감사(M6)에서 확인된 결함은 모두 실패해야 한다.
결함 주입 테스트는 검증기 내부 함수가 아니라 `main()` 의 종료 코드와 출력만 본다.
"""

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

MODELS = ["MFC-L2805DW", "HL-L2464DW"]


class Case:
    """임시 폴더의 manifest·PDF·청크·평가셋과 검증기 인자."""

    def __init__(self, root: Path, pages: int = 3):
        self.root = root
        self.raw = root / "raw"
        self.raw.mkdir()
        doc = pymupdf.open()
        for text in ("one", "two", "three")[:pages]:
            doc.new_page().insert_text((72, 72), text)
        doc.save(self.raw / "laser_ko.pdf")
        doc.close()
        pdf = self.raw / "laser_ko.pdf"
        self.manifest = {
            "documents": [
                {
                    "document_id": "laser_ko",
                    "document_type": "laser_manual",
                    "title": "t",
                    "source_url": "https://example.com/m.pdf",
                    "version": "v0",
                    "pages": pages,
                    "models": MODELS,
                    "file_name": "laser_ko.pdf",
                    "sha256": hashlib.sha256(pdf.read_bytes()).hexdigest(),
                    "size_bytes": pdf.stat().st_size,
                    "collected_at": "2026-11-20T11:33:22+09:00",
                }
            ]
        }
        self.manifest_path = root / "manifest.json"
        self.write_manifest()
        self.chunks_path = root / "chunks.jsonl"
        pipeline.main(
            [
                "--manifest",
                str(self.manifest_path),
                "--raw-dir",
                str(self.raw),
                "--output",
                str(self.chunks_path),
            ]
        )
        self.eval_path = root / "eval.jsonl"
        self.write_eval([self.item("X-1", page=2)])

    @staticmethod
    def item(qid, page=2, models=("MFC-L2805DW",), doc="laser_ko"):
        return {
            "qid": qid,
            "question": "q",
            "category": "spec",
            "target_models": list(models),
            "answerable": True,
            "key_facts": ["f"],
            "gold_evidence": [{"document_id": doc, "page": page}],
            "source": "team",
        }

    def write_manifest(self):
        self.manifest_path.write_text(json.dumps(self.manifest), encoding="utf-8")

    def write_eval(self, items, raw: str | None = None):
        text = raw if raw is not None else "".join(json.dumps(i) + "\n" for i in items)
        self.eval_path.write_text(text, encoding="utf-8")

    def rows(self) -> list[dict]:
        return [json.loads(x) for x in self.chunks_path.read_text("utf-8").splitlines()]

    def write_rows(self, rows: list[dict]):
        data = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        self.chunks_path.write_bytes(data.encode("utf-8"))  # LF 고정

    def args(self, *extra: str) -> list[str]:
        return [
            "--manifest",
            str(self.manifest_path),
            "--raw-dir",
            str(self.raw),
            "--chunks",
            str(self.chunks_path),
            "--eval",
            str(self.eval_path),
            *extra,
        ]

    def run(self, capsys, *extra: str) -> tuple[int, str]:
        rc = verify_handoff.main(self.args(*extra))
        return rc, capsys.readouterr().out


@pytest.fixture
def case(tmp_path):
    return Case(tmp_path)


# ───────────── 정상 데이터 ─────────────
def test_handoff_passes_for_consistent_files(case):
    assert verify_handoff.main(case.args()) == 0


def test_v0_chunks_pass_on_real_shape(case, capsys):
    rc, out = case.run(capsys)
    assert rc == 0 and "통과" in out


def test_v1_narrowed_models_and_multipage_chunk_pass(case, capsys):
    """v1: 모델별 부분집합 태깅과 여러 쪽에 걸친 청크는 허용된다 (적용 모델을 넓히지 않음)."""
    rows = case.rows()
    rows[0].update(applicable_models=["MFC-L2805DW"], model_tag_source="section")
    # 2~3쪽을 한 청크로: page_start=2, page_end=3
    merged = dict(rows[1], chunk_id="laser_ko:p0002:0001", page_start=2, page_end=3)
    merged.update(applicable_models=["MFC-L2805DW", "HL-L2464DW"], model_tag_source="table_row")
    case.write_rows([rows[0], merged])
    case.write_eval([case.item("X-1", page=3)])  # 3쪽은 2~3쪽 청크가 덮는다

    rc, out = case.run(capsys)
    assert rc == 0, out


# ───────────── 기존 결함 (이미 잡던 것) ─────────────
def test_handoff_fails_when_gold_page_has_no_chunk(case):
    case.write_eval([case.item("X-1", page=9)])
    assert verify_handoff.main(case.args()) == 1


def test_handoff_fails_on_crlf_and_duplicate_ids(case):
    lines = case.chunks_path.read_text(encoding="utf-8").splitlines()
    case.chunks_path.write_bytes(("\r\n".join([*lines, lines[0]]) + "\r\n").encode("utf-8"))
    assert verify_handoff.main(case.args()) == 1


# ───────────── M6 결함 주입: 모두 실패해야 한다 ─────────────
def test_zero_chunks_fails(case, capsys):
    case.write_eval([], raw="")  # 평가셋 연결 오류가 대신 실패시키지 않도록 비운다
    case.chunks_path.write_bytes(b"")
    rc, out = case.run(capsys)
    assert rc == 1 and "0개" in out


def test_missing_chunks_file_fails_with_message(case, capsys):
    case.chunks_path.unlink()
    rc, out = case.run(capsys)
    assert rc == 1 and "청크 파일" in out


def test_missing_pdf_fails_unless_skipped(case, capsys):
    (case.raw / "laser_ko.pdf").unlink()
    rc, out = case.run(capsys)
    assert rc == 1 and "PDF" in out
    rc_skip, out_skip = case.run(capsys, "--skip-pdf")
    assert rc_skip == 0 and "생략" in out_skip  # 명시적으로 생략했음이 출력에 남는다


def test_skip_pdf_still_verifies_a_pdf_that_exists_and_says_so(case, capsys):
    """--skip-pdf 는 PDF 가 없을 때만 생략한다. PDF 가 있으면 검증하고 "생략됨"이라고 쓰지 않는다 (PR #42 리뷰)."""
    rc, out = case.run(capsys, "--skip-pdf")
    assert rc == 0 and "생략" not in out and "SHA-256·크기·쪽수" in out
    case.manifest["documents"][0]["sha256"] = (
        "0" * 64
    )  # PDF 가 있으므로 --skip-pdf 여도 해시 불일치는 실패
    case.write_manifest()
    rc, out = case.run(capsys, "--skip-pdf")
    assert rc == 1 and "SHA-256 불일치" in out and "생략됨" not in out


def test_pdf_hash_mismatch_fails(case):
    (case.raw / "laser_ko.pdf").write_bytes(b"not the manifest pdf")
    assert verify_handoff.main(case.args()) == 1


def test_manifest_page_count_differs_from_pdf_fails(case, capsys):
    case.manifest["documents"][0]["pages"] = 5  # 실제 PDF 는 3쪽
    case.write_manifest()
    rc, out = case.run(capsys)
    assert rc == 1 and "쪽수" in out


def test_missing_middle_page_fails(case, capsys):
    rows = case.rows()
    case.write_rows([rows[0], rows[2]])  # 2쪽 청크 없음
    case.write_eval([case.item("X-1", page=3)])
    rc, out = case.run(capsys)
    assert rc == 1 and "누락" in out and "2" in out


def test_chunk_of_unregistered_document_fails(case, capsys):
    rows = case.rows()
    rows.append(dict(rows[0], chunk_id="manual_x:p0001:0001", document_id="manual_x"))
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1 and "manual_x" in out


def test_page_end_beyond_pdf_pages_fails(case, capsys):
    rows = case.rows()
    rows[2]["page_end"] = 9999
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1 and "9999" in out


def test_chunk_id_page_differs_from_page_start_fails(case, capsys):
    rows = case.rows()
    rows[0]["chunk_id"] = "laser_ko:p0003:0001"  # page_start=1 인데 ID 는 3쪽
    rows[2]["chunk_id"] = "laser_ko:p0001:0001"
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1 and "chunk_id" in out


def test_chunk_id_document_differs_from_document_id_fails(case, capsys):
    rows = case.rows()
    rows[0]["chunk_id"] = "inkjet_ko:p0001:0001"
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1 and "chunk_id" in out


def test_malformed_eval_line_reports_line_number_without_traceback(case, capsys):
    case.write_eval([], raw='{"qid": "X"}\nnot json at all\n')
    rc, out = case.run(capsys)
    assert rc == 1
    assert "1번째 줄" in out and "2번째 줄" in out  # 모든 잘못된 줄의 위치를 알려 준다


def test_explicit_eval_file_missing_fails(case, capsys):
    case.eval_path.unlink()
    rc, out = case.run(capsys)
    assert rc == 1 and "평가셋" in out


def test_eval_gold_document_not_in_manifest_fails(case, capsys):
    case.write_eval([case.item("X-1", doc="ghost_ko")])
    rc, out = case.run(capsys)
    assert rc == 1 and "ghost_ko" in out


def test_eval_gold_page_outside_pdf_fails(case, capsys):
    case.write_eval([case.item("X-1", page=99)])
    rc, out = case.run(capsys)
    assert rc == 1 and "99" in out


def test_duplicate_eval_qid_fails(case, capsys):
    case.write_eval([case.item("X-1"), case.item("X-1", page=3)])
    rc, out = case.run(capsys)
    assert rc == 1 and "X-1" in out


# ───────────── 모델 태깅 ─────────────
def test_v0_chunk_with_narrowed_models_fails(case, capsys):
    """model_tag_source=document 는 문서 전체 모델이어야 한다 (좁히면서 근거를 document 로 두면 거짓)."""
    rows = case.rows()
    rows[0]["applicable_models"] = ["MFC-L2805DW"]
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1 and "document" in out


def test_v1_chunk_with_model_outside_manifest_models_fails(case, capsys):
    rows = case.rows()
    rows[0].update(applicable_models=["MFC-L2805DW", "MFC-L2885DW"], model_tag_source="section")
    case.write_rows(rows)  # MFC-L2885DW 는 레이저 대상이지만 이 manifest 의 models 에 없다
    rc, out = case.run(capsys)
    assert rc == 1 and "MFC-L2885DW" in out


def test_chunk_with_empty_models_fails(case, capsys):
    rows = case.rows()
    rows[0]["applicable_models"] = []
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1


def test_chunk_with_duplicate_models_fails(case, capsys):
    rows = case.rows()
    rows[0].update(applicable_models=["MFC-L2805DW", "MFC-L2805DW"], model_tag_source="section")
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1 and "중복" in out


def test_other_family_model_fails(case, capsys):
    rows = case.rows()
    rows[0].update(applicable_models=["DCP-T830DW"], model_tag_source="section")
    case.write_rows(rows)
    rc, out = case.run(capsys)
    assert rc == 1


def test_eval_target_model_not_tagged_on_gold_page_fails(case, capsys):
    rows = case.rows()
    rows[1].update(applicable_models=["HL-L2464DW"], model_tag_source="section")
    case.write_rows(rows)  # 2쪽은 HL-L2464DW 만 태깅, 평가 대상은 MFC-L2805DW
    rc, out = case.run(capsys)
    assert rc == 1 and "X-1" in out and "MFC-L2805DW" in out


# ───────────── C 가 #29 에서 추가한 청크 검증 테스트 (c8f566d) — Case 헬퍼로 이식 ─────────────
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
def test_handoff_rejects_invalid_chunk_coverage_or_identity(case, capsys, change, message):
    # 청크 자체의 오류로 실패해야 한다. 정답 페이지 검사가 대신 실패시키지 않도록 평가셋은 비운다.
    case.write_eval([], raw="")
    rows = case.rows()
    if change == "empty":
        rows = []
    elif change == "missing_page":
        rows = rows[1:]
    else:
        rows[0].update(change)
    case.write_rows(rows)

    rc, out = case.run(capsys)
    assert rc == 1
    assert message in out
