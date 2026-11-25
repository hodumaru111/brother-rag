"""범용 수집 P1(TXT·Markdown·CSV) 테스트. 모든 입력은 실행 중 임시 경로에 합성한다(저장소에 파일 없음)."""

from __future__ import annotations

import ast
import copy
import io
import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from brag.ingest.universal import cli, pipeline
from brag.ingest.universal.chunker import ChunkPolicy, chunk_document, split_windows
from brag.ingest.universal.detector import decode_bytes, read_and_detect
from brag.ingest.universal.event_log import EventLog, sanitize_message
from brag.ingest.universal.fallback import FallbackPolicy
from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import Status
from brag.ingest.universal.normalizer import normalize_text
from brag.ingest.universal.parsers.base import ParseContext, ParseError
from brag.ingest.universal.parsers.csv import CsvParser
from brag.ingest.universal.parsers.markdown import MarkdownParser
from brag.ingest.universal.parsers.text import TextParser
from brag.ingest.universal.pipeline import (
    OutputGuardError,
    PipelineConfig,
    process_paths,
)
from brag.ingest.universal.registry import ParserRegistry, default_registry
from brag.ingest.universal.validator import validate_chunks

MD = (
    "# 제목\n\n소개 문단입니다.\n\n## 설치\n\n1. 첫째\n2. 둘째\n\n```bash\nmake setup\n```\n\n"
    "| 열A | 열B |\n|---|---|\n| 1 | 2 |\n\n## 사용\n\n마지막 문단입니다.\n"
)
# key-shaped string is assembled at runtime so the repo never contains one (fake value)
FAKE_KEY = "sk" + "-abcdefghijklmnop12345"
CSV = "이름,수량,가격\n사과,3,1000\n배,5,2000\n감,7,3000\n"
TXT = "첫 문단입니다.\n두 번째 줄.\n\n둘째 문단입니다.\n\n셋째 문단입니다.\n"


def write(tmp: Path, name: str, content: str | bytes) -> Path:
    d = tmp / "in"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return p


def run(tmp: Path, files: dict[str, str | bytes], cfg: PipelineConfig | None = None, **kw):
    paths = [write(tmp, n, c) for n, c in files.items()]
    out = kw.pop("out", tmp / "out")
    summary = process_paths(paths, cfg or PipelineConfig(), out, **kw)
    events = [
        json.loads(line) for line in summary.log_path.read_text(encoding="utf-8").splitlines()
    ]
    return summary, events


def by_name(summary, name):
    return next(r for r in summary.results if r.file_name == name)


def doc_events(events, doc_id):
    return [(e["stage"], e["event"], e["status"]) for e in events if e["document_id"] == doc_id]


class FailingParser:
    def __init__(
        self,
        name="failing",
        error="csv_malformed",
        terminal=False,
        structure=frozenset({"rows", "columns"}),
    ):
        self.name, self.version, self.structure = name, "0", structure
        self._error, self._terminal = error, terminal
        self.calls = 0

    def parse(self, text, ctx):
        self.calls += 1
        raise ParseError(
            self._error,
            "실패 C:\\Users\\bob\\secret.txt token=abcd1234efgh",
            terminal=self._terminal,
        )


class CrashingParser(FailingParser):
    def parse(self, text, ctx):
        self.calls += 1
        raise RuntimeError("boom")


class EmptyBlocksParser(FailingParser):
    def parse(self, text, ctx):
        from brag.ingest.universal.models import ParsedDocument

        self.calls += 1
        return ParsedDocument(self.name, self.version, "txt", [])


def registry_with(fmt: str, *parsers) -> ParserRegistry:
    reg = ParserRegistry()
    for i, p in enumerate(parsers):
        reg.register(fmt, p, fallback=i > 0)
    return reg


# ───────────────────────── 정상 처리 ─────────────────────────
def test_normal_txt_md_csv(tmp_path):
    s, _ = run(tmp_path, {"a.txt": TXT, "b.md": MD, "c.csv": CSV})
    assert s.counts == {"OK": 3}
    for name, fmt in (("a.txt", "txt"), ("b.md", "markdown"), ("c.csv", "csv")):
        r = by_name(s, name)
        assert r.document.effective_format == fmt and r.chunks and not r.document.fallback_used
        assert r.document.validation_status in ("PASS", "WARN")
        assert r.document.trust == "untrusted" and r.document.source_sha256
    md = by_name(s, "b.md")
    kinds = [b for b in ("heading", "code", "table", "list")]
    assert kinds  # 구조 파서 확인은 아래 파서 테스트에서
    assert any(c.heading_path[-1:] == ("설치",) for c in md.chunks)


def test_markdown_structure_blocks():
    parsed = MarkdownParser().parse(MD, ParseContext("d", Limits()))
    kinds = [(b.kind, b.heading_path) for b in parsed.blocks]
    assert ("code", ("제목", "설치")) in kinds
    assert ("table", ("제목", "설치")) in kinds and ("list", ("제목", "설치")) in kinds
    heads = [b.text for b in parsed.blocks if b.kind == "heading"]
    assert heads == ["# 제목", "## 설치", "## 사용"]
    lines = MD.split("\n")
    for b in parsed.blocks:  # 위치 = 원문 줄
        assert b.text == "\n".join(lines[b.locator.line_start - 1 : b.locator.line_end])


def test_csv_header_row_locators_and_header_repeat(tmp_path):
    p = CsvParser().parse(CSV, ParseContext("d", Limits()))
    assert p.meta["header_detected"] and p.meta["delimiter"] == "," and p.meta["columns"] == 3
    rows = [b for b in p.blocks if b.kind == "table_row"]
    assert [b.locator.row_start for b in rows] == [2, 3, 4]
    assert rows[0].locator.line_start == 2 and rows[0].locator.header_row == 1
    chunks = chunk_document("d", p, ChunkPolicy(target_chars=30, max_chars=60))
    assert len(chunks) >= 2
    for c in chunks:
        assert (
            c.text.startswith("이름 | 수량 | 가격\n")
            and c.context_header
            and "header_repeated" in c.flags
        )
    assert validate_chunks(p.blocks, chunks, 60) == []


@pytest.mark.parametrize(
    ("text", "delimiter"), [("a;b;c\n1;2;3\n4;5;6\n", ";"), ("a\tb\tc\n1\t2\t3\n4\t5\t6\n", "\t")]
)
def test_csv_delimiters(text, delimiter):
    assert CsvParser().parse(text, ParseContext("d", Limits())).meta["delimiter"] == delimiter


def test_csv_quoted_newline_cell_keeps_line_range():
    text = 'id,note\n1,"line1\nline2"\n2,plain\n'
    p = CsvParser().parse(text, ParseContext("d", Limits()))
    row = [b for b in p.blocks if b.kind == "table_row"][0]
    assert (row.locator.line_start, row.locator.line_end) == (2, 3)
    assert row.attrs["cells"][1] == "line1\nline2"


def test_csv_without_header():
    p = CsvParser().parse("1,2\n3,4\n5,6\n", ParseContext("d", Limits()))
    assert not p.meta["header_detected"] and all(b.kind == "table_row" for b in p.blocks)
    chunks = chunk_document("d", p, ChunkPolicy())
    assert "no_header" in chunks[0].flags and chunks[0].context_header is None


# ───────────────────────── 감지: 확장자 위장·인코딩·빈 파일 ─────────────────────────
def zip_bytes(names: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n in names:
            zf.writestr(n, "x")
    return buf.getvalue()


def test_extension_disguise_is_detected(tmp_path):
    s, _ = run(
        tmp_path,
        {
            "fake.txt": zip_bytes(["xl/workbook.xml"]),
            "doc.md": zip_bytes(["[Content_Types].xml", "word/document.xml"]),
            "page.csv": "<!DOCTYPE html><html><body>x</body></html>",
            "junk.txt": b"\x00\x01\x02\x03binary" * 50,
        },
    )
    for name, fmt in (("fake.txt", "xlsx"), ("doc.md", "docx"), ("page.csv", "html")):
        r = by_name(s, name)
        assert r.status is Status.UNSUPPORTED and r.detection.format == fmt
        assert r.detection.ext_mismatch and not r.chunks and not r.document.indexable
    junk = by_name(s, "junk.txt")
    assert junk.status is Status.UNSUPPORTED and "binary_content" in junk.detection.reasons
    assert junk.detection.ext_mismatch


def test_unsupported_and_unknown_extension_are_explicit(tmp_path):
    s, events = run(
        tmp_path,
        {
            "data.json": '{"a": 1}',
            "slides.pptx": zip_bytes(["ppt/presentation.xml"]),
            "x.xlsx": zip_bytes(["xl/workbook.xml"]),
        },
    )
    assert s.counts == {"UNSUPPORTED": 3}
    assert by_name(s, "data.json").error_type == "unsupported"
    assert "extension_not_supported" in by_name(s, "data.json").detection.reasons
    assert not by_name(s, "slides.pptx").detection.ext_mismatch  # 올바른 확장자
    assert by_name(s, "x.xlsx").detection.format == "xlsx"
    finals = [e for e in events if e["event"] == "final"]
    assert all(e["status"] == "UNSUPPORTED" for e in finals)


def test_csv_content_in_txt_is_flagged_but_processed(tmp_path):
    s, _ = run(tmp_path, {"t.txt": "a,b,c\n1,2,3\n4,5,6\n7,8,9\n"})
    r = by_name(s, "t.txt")
    assert r.status is Status.OK and r.detection.ext_mismatch
    assert "content_looks_like_csv" in r.detection.reasons
    assert any(p["code"] == "EXT_MISMATCH" for p in r.document.problems)


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        ("한글 문서입니다.\n둘째 줄", "utf-8"),
        ("한글 문서입니다.\n둘째 줄", "utf-8-sig"),
        ("한글 문서입니다.\n둘째 줄", "utf-16"),
        ("한글 문서입니다.\n둘째 줄", "cp949"),
        ("plain ascii text file\nsecond line here", "utf-16-le"),  # BOM 없는 UTF-16
    ],
)
def test_encodings(tmp_path, text, encoding):
    s, _ = run(tmp_path, {"e.txt": text.encode(encoding)})
    r = by_name(s, "e.txt")
    assumed = encoding in ("cp949", "utf-16-le")  # 확정이 아닌 추정 인코딩은 검수 대상
    assert r.status is (Status.REVIEW_REQUIRED if assumed else Status.OK)
    assert ("encoding_unverified" in r.document.exclusion_reasons) == assumed
    assert " ".join(c.text for c in r.chunks).replace("\n", " ") == text.replace("\n", " ")
    expect = {
        "utf-8-sig": "utf-8-sig",
        "utf-16": "utf-16",
        "cp949": "cp949",
        "utf-16-le": "utf-16-le",
    }
    assert r.detection.encoding == expect.get(encoding, "utf-8")


def test_undecodable_text_is_corrupt_not_guessed(tmp_path):
    s, _ = run(tmp_path, {"bad.txt": b"hello \xff\xfe\xfd\xfc"})
    r = by_name(s, "bad.txt")
    assert r.status is Status.FAILED and r.error_type == "corrupt" and not r.chunks
    assert not r.detection.ext_mismatch  # 깨진 텍스트는 형식 위장이 아님
    assert decode_bytes(b"hello \xff\xfe\xfd\xfc") is None


def test_lf_crlf_cr_same_content_hash(tmp_path):
    hashes = {}
    for label, nl in (("lf", "\n"), ("crlf", "\r\n"), ("cr", "\r")):
        s, _ = run(tmp_path, {f"{label}.md": MD.replace("\n", nl)}, out=tmp_path / f"o-{label}")
        hashes[label] = [c.content_sha256 for c in by_name(s, f"{label}.md").chunks]
        assert (
            by_name(s, f"{label}.md").detection.eol
            == {"lf": "LF", "crlf": "CRLF", "cr": "CR"}[label]
        )
    assert hashes["lf"] == hashes["crlf"] == hashes["cr"]
    assert normalize_text("a \r\nb\tc\u0000d\r\n") == "a\nb\tcd\n"


def test_empty_and_whitespace_files(tmp_path):
    s, _ = run(tmp_path, {"empty.txt": b"", "blank.md": "  \n\n \n"})
    assert s.counts == {"SKIPPED": 2}
    assert all(not r.chunks and not r.document.indexable for r in s.results)


def test_file_size_limit_not_bypassed(tmp_path):
    cfg = PipelineConfig(limits=Limits(max_bytes=100))
    s, events = run(tmp_path, {"big.txt": "x" * 500, "small.txt": "ok text"}, cfg)
    big = by_name(s, "big.txt")
    assert big.status is Status.FAILED and big.error_type == "too_large" and not big.chunks
    assert by_name(s, "small.txt").status is Status.OK
    assert not any(
        e["stage"] == "parse" and e["document_id"] == big.document.doc_id for e in events
    )


def test_symlink_is_refused(tmp_path):
    target = write(tmp_path, "real.txt", "내용")
    link = tmp_path / "in" / "link.txt"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("심볼릭 링크 생성 불가 환경")
    det, text = read_and_detect(link, Limits())
    assert det.status.value == "SECURITY_BLOCKED" and text is None


# ───────────────────────── Fallback ─────────────────────────
def test_malformed_csv_recovers_via_text_parser(tmp_path):
    bad = 'a,b\n1,"unterminated\n2,3\n'
    s, events = run(tmp_path, {"m.csv": bad})
    r = by_name(s, "m.csv")
    assert r.status is Status.DEGRADED and r.document.fallback_used
    assert r.document.effective_format == "txt" and r.document.parser["name"] == "text"
    assert r.document.fallback_reason == "csv_malformed"
    assert [a["status"] for a in r.attempts] == ["failed", "ok"]
    assert r.chunks and r.document.status == "DEGRADED"


def test_ragged_csv_and_prose_csv_fall_back(tmp_path):
    # 감지 표본(앞 50줄)은 규칙적이고 뒤쪽이 불규칙 → 전체 열 불일치 비율 초과
    ragged = "a,b,c\n" + "1,2,3\n" * 49 + "4,5\n" * 45
    prose = "이것은 일반 문장입니다.\n쉼표가 없는 두 번째 문장입니다.\n세 번째 문장입니다.\n"
    s, _ = run(tmp_path, {"r.csv": ragged, "p.csv": prose})
    assert by_name(s, "r.csv").document.fallback_reason == "inconsistent_columns"
    assert by_name(s, "p.csv").document.fallback_reason == "not_tabular"
    assert s.counts == {"DEGRADED": 2}
    mild = "a,b,c\n" + "1,2,3\n" * 20 + "4,5\n"  # 일부 행만 어긋나면 경고만, 파서는 성공
    s2, _ = run(tmp_path, {"mild.csv": mild}, out=tmp_path / "o2")
    r = by_name(s2, "mild.csv")
    assert r.status is Status.OK and "PARSER_WARNING" in {p["code"] for p in r.document.problems}


def test_unclosed_code_fence_recovers_markdown(tmp_path):
    s, events = run(tmp_path, {"f.md": "# 제목\n\n```py\nprint(1)\n\n본문\n"})
    r = by_name(s, "f.md")
    assert r.status is Status.DEGRADED and r.document.fallback_reason == "unclosed_code_fence"
    names = [(e["event"], e["status"]) for e in events if e["stage"] == "parse"]
    assert names == [
        ("attempt", "failed"),
        ("fallback_switch", "switch"),
        ("attempt", "ok"),
        ("degraded", "DEGRADED"),
    ]


def test_quality_failure_triggers_fallback_and_is_revalidated(tmp_path):
    reg = registry_with(
        "txt", EmptyBlocksParser("hollow", structure=frozenset({"paragraphs"})), TextParser()
    )
    s, events = run(tmp_path, {"q.txt": "내용이 있는 파일"}, PipelineConfig(registry=reg))
    r = by_name(s, "q.txt")
    assert r.status is Status.RECOVERED and r.document.fallback_reason == "quality:EMPTY_BODY"
    assert r.attempts[0]["error_type"] == "quality:EMPTY_BODY"


def test_all_parsers_fail_is_excluded(tmp_path):
    a, b = FailingParser("a"), FailingParser("b", error="not_tabular")
    s, events = run(
        tmp_path, {"x.txt": "내용"}, PipelineConfig(registry=registry_with("txt", a, b))
    )
    r = by_name(s, "x.txt")
    assert r.status is Status.FAILED and r.error_type == "not_tabular" and not r.chunks
    assert not r.document.indexable and "status_failed" in r.document.exclusion_reasons
    assert (a.calls, b.calls) == (1, 1)
    assert not (tmp_path / "out" / "artifacts" / "chunks.jsonl").read_text()  # 색인 후보 없음


def test_terminal_error_stops_fallback(tmp_path):
    a, b = FailingParser("limit", error="limit_exceeded", terminal=True), TextParser()
    s, _ = run(tmp_path, {"t.txt": "내용"}, PipelineConfig(registry=registry_with("txt", a, b)))
    r = by_name(s, "t.txt")
    assert r.status is Status.FAILED and r.error_type == "limit_exceeded"
    assert len(r.attempts) == 1  # 대체 파서로 한도를 우회하지 않는다


def test_block_size_limit_is_terminal_for_real_parsers(tmp_path):
    cfg = PipelineConfig(limits=Limits(max_block_chars=50))
    s, _ = run(tmp_path, {"long.md": "# 제목\n\n" + "가" * 200 + "\n"}, cfg)
    r = by_name(s, "long.md")
    assert r.status is Status.FAILED and r.error_type == "limit_exceeded" and len(r.attempts) == 1


def test_csv_field_limit_is_terminal(tmp_path):
    cfg = PipelineConfig(limits=Limits(max_csv_field_chars=20))
    s, _ = run(tmp_path, {"f.csv": "a,b\n" + "x" * 100 + ",2\n3,4\n5,6\n"}, cfg)
    r = by_name(s, "f.csv")
    assert r.status is Status.FAILED and r.error_type == "limit_exceeded"


def test_max_attempts_bounds_retries(tmp_path):
    parsers = [FailingParser(f"p{i}") for i in range(5)]
    cfg = PipelineConfig(
        registry=registry_with("txt", *parsers), fallback=FallbackPolicy(max_attempts=2)
    )
    s, _ = run(tmp_path, {"x.txt": "내용"}, cfg)
    assert [p.calls for p in parsers] == [1, 1, 0, 0, 0]
    assert by_name(s, "x.txt").error_type.endswith("max_attempts_exhausted")


def test_parser_crash_does_not_stop_batch(tmp_path):
    reg = registry_with(
        "txt", CrashingParser("crash", structure=frozenset({"paragraphs"})), TextParser()
    )
    s, events = run(tmp_path, {"a.txt": "첫째", "b.txt": "둘째"}, PipelineConfig(registry=reg))
    assert s.counts == {"RECOVERED": 2}
    assert all(r.attempts[0]["error_type"] == "parser_exception" for r in s.results)


def test_batch_survives_internal_error_and_partial_failures(tmp_path, monkeypatch):
    real = pipeline.process_file

    def flaky(path, cfg, log):
        if Path(path).name == "boom.txt":
            raise RuntimeError("C:\\Users\\bob\\x.txt 010-1234-5678")
        return real(path, cfg, log)

    monkeypatch.setattr(pipeline, "process_file", flaky)
    s, events = run(
        tmp_path,
        {
            "ok.txt": "정상",
            "boom.txt": "x",
            "fake.txt": zip_bytes(["word/document.xml"]),
            "empty.txt": b"",
        },
    )
    assert s.counts == {"OK": 1, "FAILED": 1, "UNSUPPORTED": 1, "SKIPPED": 1}
    assert by_name(s, "boom.txt").error_type == "internal_error"
    log_text = json.dumps(events, ensure_ascii=False)
    assert "010-1234-5678" not in log_text and "bob" not in log_text
    assert events[-1]["event"] == "end" and events[0]["event"] == "start"


# ───────────────────────── 로그 ─────────────────────────
def test_event_order_and_status_consistency(tmp_path):
    s, events = run(
        tmp_path,
        {
            "ok.md": MD,
            "rec.md": "# t\n\n```\nx\n",
            "pdf.txt": zip_bytes(["word/document.xml"]),
            "e.txt": b"",
        },
    )
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert (events[0]["stage"], events[0]["event"]) == ("batch", "start")
    assert (events[-1]["stage"], events[-1]["event"]) == ("batch", "end")
    ok = by_name(s, "ok.md")
    assert doc_events(events, ok.document.doc_id) == [
        ("detect", "done", "OK"),
        ("normalize", "done", "ok"),
        ("parse", "attempt", "ok"),
        ("validate", "source", "PASS"),
        ("chunk", "done", "ok"),
        ("validate", "chunks", "PASS"),
        ("document", "final", "OK"),
    ]
    rec = by_name(s, "rec.md")
    assert [(e[0], e[1]) for e in doc_events(events, rec.document.doc_id)][:7] == [
        ("detect", "done"),
        ("normalize", "done"),
        ("parse", "attempt"),
        ("parse", "fallback_switch"),
        ("parse", "attempt"),
        ("parse", "degraded"),
        ("validate", "source"),
    ]
    assert doc_events(events, by_name(s, "pdf.txt").document.doc_id) == [
        ("detect", "done", "UNSUPPORTED"),
        ("document", "final", "UNSUPPORTED"),
    ]
    for r in s.results:  # 문서별 최종 이벤트 상태 == 결과 상태
        finals = [
            e for e in events if e["event"] == "final" and e["document_id"] == r.document.doc_id
        ]
        assert finals and finals[-1]["status"] == r.status.value
    required = {
        "run_id",
        "document_id",
        "source_sha256",
        "ts",
        "stage",
        "event",
        "parser",
        "parser_version",
        "attempt",
        "status",
        "error_type",
        "sanitized_error_message",
        "fallback_used",
        "fallback_reason",
        "latency_ms",
        "block_count",
        "chunk_count",
        "character_count",
        "warning_count",
        "validation_status",
    }
    assert required <= set(events[0])
    final = [e for e in events if e["event"] == "final" and e["document_id"] == ok.document.doc_id][
        0
    ]
    assert (
        final["chunk_count"] == len(ok.chunks)
        and final["block_count"] > 0
        and final["latency_ms"] >= 0
    )


def test_failure_and_recovery_records_are_preserved(tmp_path):
    s, events = run(tmp_path, {"m.csv": 'a,b\n1,"x\n2,3\n'})
    attempts = [e for e in events if e["event"] == "attempt"]
    assert [a["status"] for a in attempts] == ["failed", "ok"]  # 실패가 성공으로 덮이지 않음
    assert attempts[0]["error_type"] == "csv_malformed" and attempts[1]["fallback_used"] is True
    assert attempts[1]["fallback_reason"] == "csv_malformed"
    first_log = s.log_path.read_text(encoding="utf-8")
    s2, _ = run(tmp_path, {"m.csv": 'a,b\n1,"x\n2,3\n'}, run_id="second-run")
    assert s2.log_path != s.log_path and s.log_path.read_text(encoding="utf-8") == first_log
    with pytest.raises(FileExistsError):  # 같은 run 로그는 덮어쓰지 않는다
        EventLog(s.log_path, s.run_id)


def test_logs_have_no_content_paths_or_credentials(tmp_path):
    secret_text = (
        "연락처 test.user@example.com 010-1234-5678 주민 900101-1234567\n\n"
        "키 " + FAKE_KEY + " password=hunter22\n"
    )
    reg = registry_with("txt", FailingParser("f"), TextParser())
    s, events = run(tmp_path, {"private-name.txt": secret_text}, PipelineConfig(registry=reg))
    raw = s.log_path.read_text(encoding="utf-8") + "".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "out" / "logs").glob("run-*.json")
    )
    for leak in (
        "test.user@example.com",
        "010-1234-5678",
        "900101-1234567",
        FAKE_KEY[:19],
        "hunter22",
        "abcd1234efgh",
        "bob",
        str(tmp_path),
        "연락처",
    ):
        assert leak not in raw, leak
    r = by_name(s, "private-name.txt")
    codes = {p["code"] for p in r.document.problems}
    assert {"PII_SUSPECTED", "SECRET_SUSPECTED"} <= codes
    assert r.document.validation_status == "REVIEW_REQUIRED" and not r.document.indexable
    assert {"pii_suspected", "secret_suspected"} <= set(r.document.exclusion_reasons)
    assert any("pii_suspected" in c.flags for c in r.chunks)


def test_sanitize_message_unit():
    msg = sanitize_message(
        "오류 /home/bob/a/b.txt, D:\\x\\y.csv a@b.co 01012345678 Bearer abcdef123456 api_key=zzz "
        + "x" * 400
    )
    for leak in ("/home/bob", "D:\\x", "a@b.co", "01012345678", "abcdef123456", "zzz"):
        assert leak not in msg
    assert len(msg) <= 200


# ───────────────────────── 재현성·위치·커버리지 ─────────────────────────
def fixed_clock(year: int) -> Callable[[], datetime]:
    return lambda: datetime(year, 1, 1, tzinfo=UTC)


def test_artifacts_are_reproducible_and_independent_of_logs(tmp_path):
    files = {"a.md": MD, "b.csv": CSV, "c.txt": TXT, "m.csv": 'a,b\n1,"x\n2,3\n'}
    s1, e1 = run(tmp_path, files, out=tmp_path / "o1", run_id="r1", clock=fixed_clock(2026))
    s2, e2 = run(tmp_path, files, out=tmp_path / "o2", run_id="r2", clock=fixed_clock(2030))
    for name in ("chunks.jsonl", "documents.jsonl", "report.json"):
        assert (tmp_path / "o1" / "artifacts" / name).read_bytes() == (
            tmp_path / "o2" / "artifacts" / name
        ).read_bytes()
    assert s1.chunks_sha256 == s2.chunks_sha256
    assert [e["ts"][:4] for e in e1][0] != [e["ts"][:4] for e in e2][0]  # 로그는 비결정 필드를 가짐
    uids = lambda s: [c.chunk_uid for r in s.results for c in r.chunks]  # noqa: E731
    assert uids(s1) == uids(s2) and len(set(uids(s1))) == len(uids(s1))
    # 입력 순서가 달라도 같은 산출물
    paths = [tmp_path / "in" / n for n in reversed(list(files))]
    s3 = process_paths(paths, PipelineConfig(), tmp_path / "o3")
    assert s3.chunks_sha256 == s1.chunks_sha256


def test_chunk_text_maps_to_source_lines_and_covers_all(tmp_path):
    for name, content in (("a.txt", TXT), ("b.md", MD)):
        s, _ = run(tmp_path, {name: content}, out=tmp_path / name)
        r = by_name(s, name)
        lines = normalize_text(content).split("\n")
        covered: set[int] = set()
        for c in r.chunks:
            loc = c.locators[0]
            assert 1 <= loc.line_start <= loc.line_end <= len(lines)
            covered |= set(range(loc.line_start, loc.line_end + 1))
            if len(c.spans) == 1:  # 한 블록이면 원문 줄과 정확히 일치
                assert c.text == "\n".join(lines[loc.line_start - 1 : loc.line_end])
        assert {i + 1 for i, ln in enumerate(lines) if ln.strip()} <= covered
        assert not [p for p in r.document.problems if p["level"] == "error"]


def test_overlap_is_intentional_not_an_error():
    para = " ".join(f"단어{i}" for i in range(400))
    parsed = TextParser().parse(para + "\n\n끝 문단", ParseContext("d", Limits()))
    policy = ChunkPolicy(target_chars=200, max_chars=300, overlap_chars=40)
    chunks = chunk_document("d", parsed, policy)
    split = [c for c in chunks if "split_piece" in c.flags]
    assert len(split) >= 3 and any("overlap" in c.flags for c in split)
    assert all(s.overlap_chars <= 40 for c in split for s in c.spans)
    assert any(s.overlap_chars > 0 for c in split for s in c.spans)
    assert validate_chunks(parsed.blocks, chunks, 300) == []  # 정상 overlap 은 오류가 아니다
    windows = split_windows(para, 200, 40)
    assert windows[0][0] == 0 and windows[-1][1] == len(para)


def test_coverage_missing_and_unintended_duplicate_are_detected():
    parsed = TextParser().parse("가 문단\n\n나 문단\n\n다 문단", ParseContext("d", Limits()))
    chunks = chunk_document("d", parsed, ChunkPolicy(target_chars=5, max_chars=50))
    assert len(chunks) == 3 and validate_chunks(parsed.blocks, chunks, 50) == []
    missing = validate_chunks(parsed.blocks, chunks[:-1], 50)
    assert [p.code for p in missing] == ["COVERAGE_MISSING"]
    dup = copy.deepcopy(chunks[0])
    dup.chunk_uid = "d:l1-1:9999"
    codes = {p.code for p in validate_chunks(parsed.blocks, [*chunks, dup], 50)}
    assert "UNINTENDED_DUPLICATE" in codes
    tampered = copy.deepcopy(chunks)
    tampered[1].text = "변조"
    assert {"CHUNK_TEXT_MISMATCH", "CHUNK_HASH_MISMATCH"} <= {
        p.code for p in validate_chunks(parsed.blocks, tampered, 50)
    }
    same_id = copy.deepcopy(chunks)
    same_id[1].chunk_uid = same_id[0].chunk_uid
    assert "DUPLICATE_CHUNK_ID" in {p.code for p in validate_chunks(parsed.blocks, same_id, 50)}


def test_parent_child_duplication_is_allowed():
    long_section = "# 절\n\n" + "\n\n".join(f"문단 {i} " + "내용 " * 30 for i in range(8)) + "\n"
    parsed = MarkdownParser().parse(long_section, ParseContext("d", Limits()))
    policy = ChunkPolicy(target_chars=300, max_chars=500, parent_child=True)
    chunks = chunk_document("d", parsed, policy)
    parents = [c for c in chunks if c.role == "parent"]
    kids = [c for c in chunks if c.role == "child"]
    assert (
        len(parents) == 1
        and len(kids) >= 2
        and all(k.parent_uid == parents[0].chunk_uid for k in kids)
    )
    assert validate_chunks(parsed.blocks, chunks, 500 + 4000) == []  # 부모는 겹쳐도 정상
    orphan = [c for c in chunks if c.role != "parent"]
    assert "CHUNK_PARENT_INVALID" in {p.code for p in validate_chunks(parsed.blocks, orphan, 5000)}


def test_atomic_blocks_are_not_split():
    code = "```\n" + "\n".join(f"line {i}" for i in range(80)) + "\n```"
    parsed = MarkdownParser().parse("# 코드\n\n" + code + "\n\n끝", ParseContext("d", Limits()))
    chunks = chunk_document("d", parsed, ChunkPolicy(target_chars=100, max_chars=200))
    holder = [c for c in chunks if code in c.text]
    assert len(holder) == 1 and "oversize" in holder[0].flags
    assert {p.code for p in validate_chunks(parsed.blocks, chunks, 200)} == {"CHUNK_OVERSIZE"}


def test_est_tokens_are_estimates_not_measurements(tmp_path):
    s, _ = run(tmp_path, {"a.md": MD})
    for c in by_name(s, "a.md").chunks:
        assert c.est_tokens["measured"] is False and c.est_tokens["method"] == "char_estimate_v1"
    report = json.loads(
        (tmp_path / "out" / "artifacts" / "report.json").read_text(encoding="utf-8")
    )
    assert report["est_tokens_total"]["measured"] is False


def test_exact_duplicates_are_marked_not_deleted(tmp_path):
    s, _ = run(tmp_path, {"a.txt": "같은 내용입니다.", "b.txt": "같은 내용입니다.\n"})
    a, b = by_name(s, "a.txt"), by_name(s, "b.txt")
    assert a.chunks[0].dup_of is None and b.chunks[0].dup_of == a.chunks[0].chunk_uid
    assert "exact_duplicate" in b.chunks[0].flags and len(b.chunks) == 1
    assert b.document.duplicate_of is None  # 원본 SHA 가 달라 파일 중복은 아님
    s2, _ = run(tmp_path, {"c.txt": "동일", "d.txt": "동일"}, out=tmp_path / "o2")
    assert by_name(s2, "d.txt").document.duplicate_of == by_name(s2, "c.txt").document.doc_id


# ───────────────────────── 출처·권한·가드·CLI ─────────────────────────
def test_permission_and_manifest_control_indexable(tmp_path):
    manifest = tmp_path / "m.json"
    manifest.write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "file_name": "ok.txt",
                        "source_ref": "사내 문서",
                        "permission": "permitted",
                        "owner": "A",
                        "collected_at": "2026-11-25",
                    },
                    {"file_name": "no.txt", "permission": "restricted"},
                ]
            }
        ),
        encoding="utf-8",
    )
    cfg = PipelineConfig(manifest=cli.load_manifest(manifest))
    s, _ = run(
        tmp_path, {"ok.txt": "허용 문서", "no.txt": "제한 문서", "unk.txt": "미확인 문서"}, cfg
    )
    assert by_name(s, "ok.txt").document.indexable and by_name(s, "ok.txt").chunks[0].indexable
    assert by_name(s, "ok.txt").document.source_ref == "사내 문서"
    assert not by_name(s, "no.txt").document.indexable
    assert by_name(s, "unk.txt").document.exclusion_reasons == ["permission_unknown"]
    cfg2 = PipelineConfig(manifest=cfg.manifest, allow_unknown_permission=True)
    s2, _ = run(tmp_path, {"unk.txt": "미확인 문서"}, cfg2, out=tmp_path / "o2")
    assert by_name(s2, "unk.txt").document.indexable
    assert (
        "applicable_models" not in by_name(s2, "unk.txt").chunks[0].to_dict()
    )  # 모델·쪽을 만들지 않는다


def test_output_guard_refuses_operational_paths(tmp_path):
    root = pipeline.find_repo_root()
    assert root is not None
    f = write(tmp_path, "a.txt", "x")
    for rel in ("data/processed", "data/index/sub", "data/raw", "configs", "src/brag", ".git"):
        with pytest.raises(OutputGuardError):
            process_paths([f], PipelineConfig(), root / rel / "universal-out")
    assert not (root / "data" / "processed" / "universal-out").exists()


def test_cli_exit_codes_and_outputs(tmp_path, capsys):
    write(tmp_path, "a.md", MD)
    write(tmp_path, "b.csv", CSV)
    out = tmp_path / "cli-out"
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(out)]) == 0
    assert "OK=2" in capsys.readouterr().out
    assert (out / "artifacts" / "chunks.jsonl").is_file() and list(
        (out / "logs").glob("events-*.jsonl")
    )
    write(tmp_path, "x.docx", zip_bytes(["word/document.xml"]))
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o2")]) == 0
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o3"), "--strict"]) == 1
    write(tmp_path, "bad.txt", b"hello \xff\xfe\xfd\xfc")
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o4")]) == 1
    root = pipeline.find_repo_root()
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(root / "data" / "processed" / "u")]) == 2
    assert (
        cli.main(
            [
                "-i",
                str(tmp_path / "in"),
                "-o",
                str(tmp_path / "o5"),
                "--manifest",
                str(tmp_path / "none.json"),
            ]
        )
        == 2
    )


def test_policy_validation():
    with pytest.raises(ValueError):
        ChunkPolicy(target_chars=500, max_chars=100)


# ───────────────────────── 기존 운영 모듈 불변·격리 ─────────────────────────
FORBIDDEN_IMPORTS = (
    "brag.schemas",
    "brag.retrieve",
    "brag.generate",
    "brag.app",
    "brag.evaluate",
    "brag.pipeline",
    "brag.run",
)


def test_universal_does_not_import_operational_modules_and_vice_versa():
    src = Path(__file__).resolve().parents[1] / "src" / "brag"
    for path in (src / "ingest" / "universal").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods = [node.module]
            for m in mods:
                assert not m.startswith(FORBIDDEN_IMPORTS), f"{path.name} imports {m}"
    for path in src.rglob("*.py"):
        if "universal" in path.parts:
            continue
        assert "ingest.universal" not in path.read_text(encoding="utf-8"), path


def test_default_registry_declares_supported_formats_only():
    assert default_registry().formats() == ["csv", "markdown", "txt"]
    assert [p.name for p in default_registry().chain("csv")] == ["csv", "text"]
    assert default_registry().chain("pdf") == []
