"""scripts/verify_handoff.py 의 청크·평가셋 검사 회귀 테스트 (pymupdf·PDF 없이 `--skip-pdf` 로 실행).

PR #42 리뷰(C): chunk_id 는 서버(`brag.generate.store`)와 같은 규칙으로 전체 일치를 검사해야 하고,
줄 구분은 JSONL 의 `\\n` 만 쓰며, 오류 출력에는 청크·질문 본문이 섞이면 안 된다.
"""

import importlib.util
import json
from pathlib import Path

import pytest

from brag.generate.store import _CHUNK_ID as SERVER_CHUNK_ID
from brag.generate.store import ChunkStore
from brag.schemas import Chunk

SPEC = importlib.util.spec_from_file_location(
    "verify_handoff", Path(__file__).resolve().parents[1] / "scripts" / "verify_handoff.py"
)
verify_handoff = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verify_handoff)

MODELS = ["MFC-L2805DW", "HL-L2464DW"]
DOC = {
    "document_id": "laser_ko",
    "document_type": "laser_manual",
    "title": "t",
    "source_url": "https://example.com/m.pdf",
    "version": "v0",
    "pages": 3,
    "models": MODELS,
    "file_name": "laser_ko.pdf",
    "sha256": "0" * 64,
    "size_bytes": 1,
    "collected_at": "2026-11-20T11:33:22+09:00",
}


def _chunk(page: int, **over) -> Chunk:
    data = {
        "chunk_id": f"laser_ko:p{page:04d}:0001",
        "document_id": "laser_ko",
        "document_type": "laser_manual",
        "applicable_models": MODELS,
        "model_tag_source": "document",
        "title": "t",
        "page_start": page,
        "page_end": page,
        "source_url": "https://example.com/m.pdf",
        "version": "v0",
        "collected_at": "2026-11-20T11:33:22+09:00",
        "text": f"page {page}",
    }
    return Chunk(**{**data, **over})


def _row(page: int, **over) -> dict:
    """검증을 거치지 않은 원시 행 (잘못된 chunk_id 처럼 Chunk 가 만들어 주지 않는 값을 넣기 위해)."""
    return _chunk(page).model_dump(mode="json") | over


def _line(c) -> str:
    return c.model_dump_json() if isinstance(c, Chunk) else json.dumps(c, ensure_ascii=False)


class Env:
    def __init__(self, root: Path):
        self.root = root
        (root / "raw").mkdir()
        self.manifest = root / "manifest.json"
        self.manifest.write_text(json.dumps({"documents": [DOC]}), encoding="utf-8")
        self.chunks = root / "chunks.jsonl"
        self.eval = root / "eval.jsonl"
        item = {
            "qid": "X-1", "question": "q", "category": "spec", "target_models": ["MFC-L2805DW"],
            "answerable": True, "key_facts": ["f"], "source": "team",
            "gold_evidence": [{"document_id": "laser_ko", "page": 2}],
        }  # fmt: skip
        self.eval.write_text(json.dumps(item) + "\n", encoding="utf-8")
        self.write([_chunk(1), _chunk(2), _chunk(3)])

    def write(self, chunks, raw: str | None = None):
        text = raw if raw is not None else "".join(_line(c) + "\n" for c in chunks)
        self.chunks.write_bytes(text.encode("utf-8"))

    def run(self, capsys, *extra: str) -> tuple[int, str]:
        argv = ["--manifest", str(self.manifest), "--raw-dir", str(self.root / "raw")]
        argv += ["--chunks", str(self.chunks), "--eval", str(self.eval), "--skip-pdf", *extra]
        rc = verify_handoff.main(argv)
        return rc, capsys.readouterr().out


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


GOOD_IDS = ["laser_ko:p0001:0001"]
BAD_IDS = [
    "laser_ko:p0001:0001\n",  # 끝의 줄바꿈 (PR #42 리뷰 재현)
    "laser_ko:p0001:0001\n\n",
    "laser_ko:p0001:0001 ",
    "laser_ko:p0001:0001\t",
    " laser_ko:p0001:0001",
    "laser_ko:p0001:0001x",
    "xlaser_ko:p0001:0001",
    "laser_ko:p001:0001",
    "laser_ko:p0001:001",
]


def test_valid_chunk_ids_still_pass(env, capsys):
    rc, out = env.run(capsys)
    assert rc == 0, out


@pytest.mark.parametrize("bad_id", BAD_IDS)
def test_chunk_id_must_match_the_whole_string(env, capsys, bad_id):
    env.write([_row(1, chunk_id=bad_id), _chunk(2), _chunk(3)])
    rc, out = env.run(capsys)
    assert rc == 1 and "chunk_id" in out, out


@pytest.mark.parametrize(
    "chunk_id", [*GOOD_IDS, *BAD_IDS, "a:b:p0001:0001", "laser_ko:p10000:0001"]
)
def test_verifier_pattern_matches_the_server_pattern(chunk_id):
    ours = verify_handoff._CHUNK_ID.fullmatch(chunk_id) is not None
    assert ours == (SERVER_CHUNK_ID.fullmatch(chunk_id) is not None)


@pytest.mark.parametrize("bad_id", BAD_IDS)
def test_whatever_the_server_rejects_the_verifier_rejects(env, capsys, bad_id):
    env.write([_row(1, chunk_id=bad_id), _chunk(2), _chunk(3)])
    with pytest.raises(ValueError):
        ChunkStore.from_jsonl(env.chunks)  # 서버는 시작할 때 거부한다
    assert env.run(capsys)[0] == 1  # 검증기도 같은 파일을 통과시키지 않는다


# ───────────── 줄 구분은 \n 만 ─────────────
def test_unicode_line_separators_inside_text_do_not_split_records(env, capsys):
    tricky = "a" + chr(0x2028) + "b" + chr(0x2029) + "c" + chr(0x85) + "d"
    env.write([_chunk(1, text=tricky), _chunk(2), _chunk(3)])
    ChunkStore.from_jsonl(env.chunks)  # 서버는 읽는다
    rc, out = env.run(capsys)
    assert rc == 0, out  # 검증기도 스키마 오류 없이 통과해야 한다


@pytest.mark.parametrize("trailing", ["", "\n"])
def test_file_with_or_without_final_newline_passes(env, capsys, trailing):
    text = "\n".join(c.model_dump_json() for c in (_chunk(1), _chunk(2), _chunk(3))) + trailing
    env.write([], raw=text)
    assert env.run(capsys)[0] == 0


def test_blank_line_in_the_middle_and_empty_file_still_fail(env, capsys):
    lines = [c.model_dump_json() for c in (_chunk(1), _chunk(2), _chunk(3))]
    env.write([], raw=lines[0] + "\n\n" + lines[1] + "\n" + lines[2] + "\n")
    rc, out = env.run(capsys)
    assert rc == 1 and "2번째 줄이 비어 있다" in out
    env.write([], raw="")
    rc, out = env.run(capsys)
    assert rc == 1 and "청크가 0개" in out


# ───────────── manifest 오류의 원인 보고 ─────────────
def test_chunks_of_a_document_with_an_invalid_manifest_entry_are_not_called_unregistered(
    env, capsys
):
    env.manifest.write_text(json.dumps({"documents": [{**DOC, "pages": 0}]}), encoding="utf-8")
    rc, out = env.run(capsys)
    assert rc == 1
    assert "pages 는 1 이상의 정수" in out  # 진짜 원인
    assert "manifest 미등록 문서" not in out  # 잘못된 원인으로 보고하지 않는다
    assert "manifest 항목 오류" in out


def test_chunk_of_truly_unregistered_document_is_still_reported(env, capsys):
    rows = [
        _chunk(1),
        _chunk(2),
        _chunk(3),
        _chunk(1, chunk_id="manual_x:p0001:0001", document_id="manual_x"),
    ]
    env.write(rows)
    rc, out = env.run(capsys)
    assert rc == 1 and "manifest 미등록 문서" in out and "manual_x" in out


# ───────────── 본문 누출 방지 ─────────────
def test_error_output_never_contains_chunk_or_question_text(env, capsys):
    marker = "SECRET-CHUNK-BODY-7731"
    bad_schema = _chunk(1).model_dump(mode="json") | {"page_start": 0, "text": marker}
    wrong_id = _chunk(2, chunk_id="laser_ko:p0003:0001", text=marker)
    env.write([wrong_id, _chunk(3, text=marker)], raw="".join(
        [json.dumps(bad_schema, ensure_ascii=False) + "\n", wrong_id.model_dump_json() + "\n", _chunk(3, text=marker).model_dump_json() + "\n"]
    ))  # fmt: skip
    q_marker = "SECRET-QUESTION-TEXT-5512"
    bad_item = {
        "qid": "X-9",
        "question": q_marker,
        "category": "nope",
        "answerable": True,
        "source": "team",
    }
    env.eval.write_text(
        env.eval.read_text(encoding="utf-8") + json.dumps(bad_item) + "\n", encoding="utf-8"
    )
    rc, out = env.run(capsys)
    assert rc == 1 and "스키마 오류" in out and "형식 오류" in out
    assert marker not in out and q_marker not in out


# ───────────── --skip-pdf 안내 ─────────────
def test_skip_notice_is_printed_when_a_pdf_was_actually_skipped(env, capsys):
    rc, out = env.run(capsys)
    assert rc == 0
    assert "[생략]" in out and "통과 (PDF 해시·쪽수 검증 생략됨" in out
