"""범용 수집 P1 품질 보강 테스트: 구조 손실 복구(DEGRADED)·Detector/CSV·로그 허용값·출력 경로 보호."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from brag.ingest.universal import cli
from brag.ingest.universal.event_log import EventLog, error_message, sanitize_message
from brag.ingest.universal.guard import (
    OutputGuardError,
    assert_output_safe,
    ensure_subdir,
    real,
    related_roots,
    safe_write,
)
from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import Status
from brag.ingest.universal.parsers.base import ParseContext
from brag.ingest.universal.parsers.csv import CsvParser, decide_header
from brag.ingest.universal.pipeline import PipelineConfig, process_paths

BAD_CSV = 'id,note\n1,"unterminated\n2,3\n'
BAD_MD = "# 제목\n\n```py\nprint(1)\n\n본문\n"


def write(tmp: Path, name: str, content: str | bytes) -> Path:
    d = tmp / "in"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return p


def run(tmp: Path, files: dict[str, str | bytes], cfg: PipelineConfig | None = None, **kw):
    paths = [write(tmp, n, c) for n, c in files.items()]
    out = kw.pop("out", tmp / "out")
    summary = process_paths(paths, cfg or PipelineConfig(allow_unknown_permission=True), out, **kw)
    events = [json.loads(x) for x in summary.log_path.read_text(encoding="utf-8").splitlines()]
    return summary, events


def one(summary, name):
    return next(r for r in summary.results if r.file_name == name)


# ───────────────────────── 3.1 Fallback: 구조 손실 구분 ─────────────────────────
def test_status_values_cover_the_recommended_model():
    assert {s.value for s in Status} >= {
        "OK",
        "RECOVERED",
        "DEGRADED",
        "REVIEW_REQUIRED",
        "FAILED",
        "UNSUPPORTED",
        "NEEDS_OCR",
    }


def test_csv_fallback_to_text_is_degraded_not_recovered(tmp_path):
    s, events = run(tmp_path, {"m.csv": BAD_CSV})
    r = one(s, "m.csv")
    assert r.status is Status.DEGRADED and r.document.status == "DEGRADED"
    rec = r.document.recovery
    assert rec["original_parser"] == {"name": "csv", "version": "1"}
    assert rec["fallback_parser"] == {"name": "text", "version": "1"}
    assert rec["reason"] == "csv_malformed" and rec["review_required"] is False
    assert set(rec["structure_loss"]) == {"rows", "columns", "header"}
    assert r.chunks and r.document.effective_format == "txt"  # 텍스트는 보존
    assert not r.document.indexable and "structure_degraded" in r.document.exclusion_reasons
    assert not any(c.indexable for c in r.chunks)  # 청크에도 보류 표시
    assert any(p["code"] == "STRUCTURE_LOSS" for p in r.document.problems)
    kinds = [(e["event"], e["status"]) for e in events if e["stage"] == "parse"]
    assert ("degraded", "DEGRADED") in kinds and ("recovered", "RECOVERED") not in kinds


def test_markdown_fallback_loses_headings_code_tables_lists(tmp_path):
    s, _ = run(tmp_path, {"f.md": BAD_MD})
    r = one(s, "f.md")
    assert r.status is Status.DEGRADED
    assert set(r.document.recovery["structure_loss"]) == {"headings", "code", "tables", "lists"}


def test_allow_degraded_opts_in_but_status_stays_degraded(tmp_path):
    cfg = PipelineConfig(allow_unknown_permission=True, allow_degraded=True)
    s, _ = run(tmp_path, {"m.csv": BAD_CSV}, cfg)
    r = one(s, "m.csv")
    assert r.status is Status.DEGRADED and r.document.indexable  # 명시적 허용일 때만
    assert "structure_degraded" not in r.document.exclusion_reasons


def test_same_structure_fallback_is_recovered_and_indexable(tmp_path):
    from brag.ingest.universal.parsers.text import TextParser
    from brag.ingest.universal.registry import ParserRegistry

    class Primary:
        name, version, structure = "primary", "1", frozenset({"paragraphs"})

        def parse(self, text, ctx):
            from brag.ingest.universal.parsers.base import ParseError

            raise ParseError("empty_text", "x")

    reg = ParserRegistry()
    reg.register("txt", Primary())
    reg.register("txt", TextParser(), fallback=True)
    s, _ = run(
        tmp_path, {"a.txt": "내용"}, PipelineConfig(registry=reg, allow_unknown_permission=True)
    )
    r = one(s, "a.txt")
    assert r.status is Status.RECOVERED and r.document.recovery["structure_loss"] == []
    assert r.document.indexable


def test_degraded_with_pii_becomes_review_required(tmp_path):
    s, _ = run(tmp_path, {"m.csv": BAD_CSV + "x,mail me a.b@example.com\n"})
    r = one(s, "m.csv")
    assert r.status is Status.REVIEW_REQUIRED
    assert r.document.recovery["review_required"] is True and r.document.recovery["structure_loss"]
    assert {"pii_suspected", "structure_degraded"} <= set(r.document.exclusion_reasons)


def test_restricted_permission_requires_review(tmp_path):
    manifest = {"by_name": {"a.txt": {"permission": "restricted"}}, "by_sha": {}}
    s, _ = run(
        tmp_path,
        {"a.txt": "내용"},
        PipelineConfig(manifest=manifest, allow_unknown_permission=True),
    )
    r = one(s, "a.txt")
    assert (
        r.status is Status.REVIEW_REQUIRED
        and "permission_restricted" in r.document.exclusion_reasons
    )


def test_fallback_still_blocked_for_terminal_and_detector_limits(tmp_path):
    cfg = PipelineConfig(
        limits=Limits(max_csv_columns=3, max_bytes=2000), allow_unknown_permission=True
    )
    wide = "a,b,c,d,e\n1,2,3,4,5\n6,7,8,9,10\n"
    s, _ = run(tmp_path, {"wide.csv": wide, "big.txt": "x" * 3000}, cfg)
    assert one(s, "wide.csv").status is Status.FAILED and len(one(s, "wide.csv").attempts) == 1
    assert one(s, "wide.csv").error_type == "limit_exceeded"
    assert one(s, "big.txt").status is Status.FAILED and one(s, "big.txt").error_type == "too_large"
    long_lines = PipelineConfig(limits=Limits(max_lines=5), allow_unknown_permission=True)
    s2, _ = run(
        tmp_path,
        {"lines.txt": "\n".join(f"줄 {i}" for i in range(20))},
        long_lines,
        out=tmp_path / "o2",
    )
    assert one(s2, "lines.txt").status is Status.FAILED and len(one(s2, "lines.txt").attempts) == 1


def test_cli_strict_counts_degraded_and_review(tmp_path, capsys):
    write(tmp_path, "m.csv", BAD_CSV)
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o1")]) == 0
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o2"), "--strict"]) == 1
    assert "DEGRADED=1" in capsys.readouterr().out


# ───────────────────────── 3.2 Detector·CSV ─────────────────────────
def test_tsv_extension_is_supported_and_uses_tabs_only(tmp_path):
    tsv = "id\tname\tnote\n1\tKim\ta, b, c\n2\tLee\tx, y, z\n"
    s, _ = run(tmp_path, {"t.tsv": tsv})
    r = one(s, "t.tsv")
    assert r.status is Status.OK and r.detection.format == "csv"
    rows = [b for b in r.chunks[0].text.split("\n")]
    assert rows[0] == "id | name | note" and "a, b, c" in rows[1]  # 쉼표는 구분자가 아님
    comma_in_tsv = "a,b,c\n1,2,3\n4,5,6\n"  # 선언은 TSV 인데 쉼표 표 → 다른 구분자로 추정하지 않음
    s2, _ = run(tmp_path, {"c.tsv": comma_in_tsv}, out=tmp_path / "o2")
    assert one(s2, "c.tsv").status is Status.DEGRADED
    assert one(s2, "c.tsv").document.recovery["reason"] == "not_tabular"


def test_extension_content_mismatches_are_flagged(tmp_path):
    md_in_csv = "# 제목\n\n본문 문단입니다.\n\n## 소제목\n\n```\ncode\n```\n"
    csv_in_txt = "a,b,c\n1,2,3\n4,5,6\n7,8,9\n"
    s, _ = run(tmp_path, {"d.csv": md_in_csv, "n.txt": csv_in_txt})
    d, n = one(s, "d.csv"), one(s, "n.txt")
    assert d.detection.ext_mismatch and "content_looks_like_markdown" in d.detection.reasons
    assert d.status is Status.DEGRADED  # CSV 로 확정하지 않고 구조 손실로 기록
    assert n.detection.ext_mismatch and n.status is Status.OK  # 선언한 확장자 파서 사용 + 경고
    assert any(p["code"] == "EXT_MISMATCH" for p in n.document.problems)


def test_invalid_utf8_bom_is_corrupt_not_a_crash(tmp_path):
    s, events = run(
        tmp_path,
        {
            "b1.txt": b"\xef\xbb\xbfhello \xff\xfe bad",
            "b2.txt": b"\xef\xbb\xbf" + "한글".encode("cp949"),
        },
    )
    for name in ("b1.txt", "b2.txt"):
        r = one(s, name)
        assert (
            r.status is Status.FAILED and r.error_type == "corrupt" and not r.chunks
        )  # internal_error 아님
    assert not any(e["error_type"] == "internal_error" for e in events)


def test_bom_in_the_middle_is_stripped_not_corrupting(tmp_path):
    s, _ = run(tmp_path, {"m.txt": "첫 줄\n\ufeff둘째 줄\n\ufeff\ufeff셋째"})
    r = one(s, "m.txt")
    assert r.status is Status.OK and "\ufeff" not in r.chunks[0].text


def test_guessed_encodings_are_reviewed_not_confirmed(tmp_path):
    korean = "한글 문서입니다.\n둘째 줄입니다."
    s, _ = run(tmp_path, {"k.txt": korean.encode("cp949")})
    r = one(s, "k.txt")
    assert r.status is Status.REVIEW_REQUIRED and r.detection.encoding == "cp949"
    assert "encoding_assumed:cp949" in r.detection.reasons and not r.document.indexable
    assert any(p["code"] == "ENCODING_ASSUMED" for p in r.document.problems)
    accepted = PipelineConfig(allow_unknown_permission=True, accept_guessed_encoding=True)
    s2, _ = run(tmp_path, {"k.txt": korean.encode("cp949")}, accepted, out=tmp_path / "o2")
    r2 = one(s2, "k.txt")
    assert r2.status is Status.OK and r2.document.indexable  # 명시적 수용 시에만 확정
    assert any(p["code"] == "ENCODING_ASSUMED" for p in r2.document.problems)  # 경고는 남음
    s3, _ = run(
        tmp_path,
        {"u.txt": "plain ascii text\nsecond line".encode("utf-16-le")},
        out=tmp_path / "o3",
    )
    assert one(s3, "u.txt").status is Status.REVIEW_REQUIRED


def test_non_korean_legacy_or_binary_like_bytes_are_not_guessed_as_cp949(tmp_path):
    s, _ = run(
        tmp_path,
        {
            "latin.txt": "caf\xe9 cr\xe8me br\xfbl\xe9e".encode("latin-1"),
            "kanji.txt": "日本語のテキスト".encode("shift_jis"),
        },
    )
    for name in ("latin.txt", "kanji.txt"):
        r = one(s, name)
        assert r.status is Status.FAILED and r.error_type == "corrupt" and not r.chunks
        assert not r.document.indexable


def test_bomless_utf16_korean_is_not_silently_accepted(tmp_path):
    s, _ = run(tmp_path, {"k.txt": "한글 문서입니다. 둘째 문장입니다.".encode("utf-16-le")})
    r = one(s, "k.txt")
    # 판별 한계: NUL 비율이 낮은 한글 위주 UTF-16 은 정상으로 확정하지 않고 손상·바이너리로 기록(색인 제외)
    assert r.status in (Status.FAILED, Status.UNSUPPORTED) and not r.chunks
    assert r.status is not Status.OK and not r.document.indexable


def test_multiline_and_quoted_csv_cells_round_trip(tmp_path):
    text = 'id,note,memo\n1,"line1\nline2","He said ""hi"", ok"\n2,plain,"a,b"\n'
    s, _ = run(tmp_path, {"q.csv": text})
    r = one(s, "q.csv")
    assert r.status is Status.OK and not [p for p in r.document.problems if p["level"] == "error"]
    p = CsvParser().parse(text, ParseContext("d", Limits()))
    rows = [b for b in p.blocks if b.kind == "table_row"]
    assert rows[0].attrs["cells"] == ["1", "line1\nline2", 'He said "hi", ok']
    assert (rows[0].locator.line_start, rows[0].locator.line_end, rows[0].locator.row_start) == (
        2,
        3,
        2,
    )
    assert rows[1].attrs["cells"][2] == "a,b" and rows[1].locator.line_start == 4


def test_text_only_csv_does_not_mistake_first_data_row_for_header():
    text = "apple,red\nbanana,yellow\ncherry,red\n"
    p = CsvParser().parse(text, ParseContext("d", Limits()))
    assert not p.meta["header_detected"] and p.meta["header_uncertain"]
    assert "header_uncertain" in p.warnings
    assert [b.kind for b in p.blocks] == ["table_row"] * 3  # 첫 행도 데이터로 보존
    forced = CsvParser().parse(text, ParseContext("d", Limits(), {"csv_header": "yes"}))
    assert forced.meta["header_detected"] and forced.blocks[0].kind == "header"
    denied = CsvParser().parse(
        "id,name\n1,Kim\n2,Lee\n", ParseContext("d", Limits(), {"csv_header": "no"})
    )
    assert not denied.meta["header_detected"] and denied.blocks[0].kind == "table_row"


def test_header_decision_needs_evidence():
    assert decide_header([["id", "name"], ["1", "Kim"], ["2", "Lee"]], 2) == (True, False)
    assert decide_header([["1", "2"], ["3", "4"]], 2) == (False, False)  # 숫자 첫 행은 헤더 아님
    assert decide_header([["name", "color"], ["apple", "red"]], 2) == (False, True)  # 근거 없음
    assert decide_header([["a", "b"]], 2) == (False, True)  # 헤더만 있어도 단정하지 않음
    assert decide_header([["x", "x"], ["1", "2"]], 2) == (
        False,
        False,
    )  # 중복 이름은 헤더 모양 아님


def test_ragged_threshold_boundary():
    def parse(bad: int, good: int = 14):
        text = "a,b,c\n" + "1,2,3\n" * good + "4,5\n" * bad
        return CsvParser().parse(text, ParseContext("d", Limits()))

    assert "ragged_rows:4" in parse(4).warnings  # 4/19 ≈ 21% → 경고만
    from brag.ingest.universal.parsers.base import ParseError

    with pytest.raises(ParseError) as exc:
        parse(8)  # 8/23 ≈ 35% → 구조 불일치
    assert exc.value.error_type == "inconsistent_columns" and not exc.value.terminal


def test_csv_field_limit_and_fallback_bypass(tmp_path):
    cfg = PipelineConfig(limits=Limits(max_csv_field_chars=20), allow_unknown_permission=True)
    s, _ = run(tmp_path, {"f.csv": "a,b\n" + "x" * 100 + ",2\n3,4\n5,6\n"}, cfg)
    r = one(s, "f.csv")
    assert r.status is Status.FAILED and r.error_type == "limit_exceeded" and len(r.attempts) == 1


# ───────────────────────── 3.3 로그 허용값·안전 메시지 ─────────────────────────
def test_error_messages_come_from_a_fixed_catalog(tmp_path):
    from brag.ingest.universal.parsers.base import ParseError
    from brag.ingest.universal.registry import ParserRegistry

    class Leaky:
        name, version, structure = "leaky", "1", frozenset({"rows"})

        def parse(self, text, ctx):
            raise ParseError(
                "csv_malformed", "원문 '비밀 내용' C:\\Users\\bob\\x.csv a@b.co token=abcd1234efgh"
            )

    reg = ParserRegistry()
    reg.register("txt", Leaky())
    s, events = run(
        tmp_path,
        {"p.txt": "비밀 내용 포함 문서"},
        PipelineConfig(registry=reg, allow_unknown_permission=True),
    )
    raw = s.log_path.read_text(encoding="utf-8")
    for leak in ("비밀 내용", "bob", "a@b.co", "abcd1234efgh"):
        assert leak not in raw
    failed = [e for e in events if e["event"] == "attempt"][0]
    assert failed["error_type"] == "csv_malformed"
    assert (
        failed["sanitized_error_message"]
        == error_message("csv_malformed")
        == "csv structure is malformed"
    )
    assert s.log_violations == 0


def test_event_field_values_are_validated_and_counted():
    log = EventLog(None, "r1")
    row = log.emit(
        "<script>",
        "bogus",
        status="weird",
        document_id="../etc/passwd",
        source_sha256="zz",
        parser="Bad Parser!",
        parser_version="v 1",
        attempt=-1,
        latency_ms=-5,
        chunk_count=True,
        error_type="not_a_code",
        fallback_reason="free text",
    )
    for f in (
        "stage",
        "event",
        "status",
        "document_id",
        "source_sha256",
        "parser",
        "parser_version",
        "error_type",
        "fallback_reason",
    ):
        assert row[f] == "INVALID", f
    assert row["attempt"] is None and row["latency_ms"] is None and row["chunk_count"] is None
    assert set(log.violations) >= {
        "stage",
        "event",
        "status",
        "document_id",
        "attempt",
        "error_type",
        "chunk_count",
    }
    ok = EventLog(None, "r2")
    ok.emit(
        "parse",
        "attempt",
        status="ok",
        document_id="doc-" + "a" * 16,
        source_sha256="b" * 64,
        parser="csv",
        parser_version="1",
        attempt=1,
        page_number=3,
        latency_ms=1.5,
        block_count=2,
    )
    assert ok.violations == [] and ok.events[0]["page_number"] == 3


def test_free_text_detail_is_ascii_safe_or_redacted():
    log = EventLog(None, "r3")
    assert log.emit("batch", "start", message="files=3")["sanitized_error_message"] == "files=3"
    assert (
        log.emit("batch", "start", message="한글 원문 문장")["sanitized_error_message"]
        == "<redacted>"
    )
    masked = log.emit("batch", "start", message="see /home/bob/a.txt and a@b.co")[
        "sanitized_error_message"
    ]
    assert "bob" not in masked and "a@b.co" not in masked
    assert error_message("quality:EMPTY_BODY") and error_message("quality:BOGUS") is None
    assert (
        error_message("limit_exceeded|max_attempts_exhausted") == "a processing limit was exceeded"
    )
    assert len(sanitize_message("x" * 500)) <= 200


def test_artifacts_do_not_contain_log_only_fields(tmp_path):
    s, _ = run(tmp_path, {"a.txt": "내용", "m.csv": BAD_CSV}, run_id="fixed-run-77")
    for name in ("chunks.jsonl", "documents.jsonl", "report.json"):
        data = (tmp_path / "out" / "artifacts" / name).read_text(encoding="utf-8")
        assert "fixed-run-77" not in data and "latency_ms" not in data and '"ts"' not in data
    run_json = json.loads(
        (tmp_path / "out" / "logs" / "run-fixed-run-77.json").read_text(encoding="utf-8")
    )
    assert run_json["log_violations"] == 0
    with pytest.raises(FileExistsError):  # 이전 실행 기록은 덮어쓰지 않는다
        safe_write(
            tmp_path / "out" / "logs" / "run-fixed-run-77.json",
            b"{}",
            tmp_path / "out",
            overwrite=False,
        )


# ───────────────────────── 출력 경로 보호(실제 경로) ─────────────────────────
def make_dir_link(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if os.name == "nt":  # 관리자 권한 없이 만들 수 있는 junction
        done = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True
        )
        return done.returncode == 0
    return False


@pytest.fixture
def fake_repo(tmp_path):
    root = tmp_path / "repo"
    for rel in (
        "data/raw",
        "data/processed",
        "data/index",
        "configs",
        "src",
        "eval",
        "docs",
        "scripts",
        "tests",
    ):
        (root / rel).mkdir(parents=True)
    (root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (root / ".git").mkdir()
    return root


@pytest.mark.parametrize(
    "rel",
    [
        "data/raw/out",
        "data/processed/out",
        "data/index/out",
        "data/index.bak-20261124",
        "data/index.old/x",
        "data/.vector-build-abc",
        "data/chunks-backup/x",
        "data/processed.bak",
        "configs",
        "src/brag",
        "eval",
        "deploy/x",
        "scripts",
        "tests/x",
        "docs/x",
        ".github/x",
        ".git",
        ".git/objects/x",
        "data",
        ".",
    ],
)
def test_guard_refuses_protected_paths(fake_repo, rel):
    with pytest.raises(OutputGuardError):
        assert_output_safe(fake_repo / rel, repo_root=fake_repo)


def test_guard_allows_ordinary_output_locations(fake_repo, tmp_path):
    assert_output_safe(tmp_path / "somewhere" / "out", repo_root=fake_repo)
    assert_output_safe(fake_repo / "data" / "universal-out", repo_root=fake_repo)
    assert_output_safe(fake_repo / "results" / "universal", repo_root=fake_repo)


def test_guard_resolves_dotdot_traversal(fake_repo, tmp_path):
    sneaky = tmp_path / "x" / ".." / "repo" / "docs" / ".." / "data" / "processed" / "u"
    with pytest.raises(OutputGuardError):
        assert_output_safe(sneaky, repo_root=fake_repo)
    with pytest.raises(OutputGuardError):
        assert_output_safe(fake_repo / "results" / ".." / "src" / "x", repo_root=fake_repo)


def test_guard_follows_links_to_protected_locations(fake_repo, tmp_path):
    link = tmp_path / "innocent-looking"
    if not make_dir_link(link, fake_repo / "data" / "processed"):
        pytest.skip("링크 생성 불가 환경")
    with pytest.raises(OutputGuardError):
        assert_output_safe(link / "out", repo_root=fake_repo)
    with pytest.raises(OutputGuardError):
        process_paths(
            [write(tmp_path, "a.txt", "x")], PipelineConfig(), link / "out", repo_root=fake_repo
        )
    assert list((fake_repo / "data" / "processed").iterdir()) == []  # 아무것도 쓰이지 않음


@pytest.fixture
def worktrees(tmp_path):
    main, wt, other = tmp_path / "main", tmp_path / "wt1", tmp_path / "wt2"
    for r in (main, wt, other):
        for rel in ("data/processed", "src", "docs"):
            (r / rel).mkdir(parents=True)
    (main / ".git").mkdir()
    for name, root in (("wt1", wt), ("wt2", other)):
        meta = main / ".git" / "worktrees" / name
        meta.mkdir(parents=True)
        (meta / "gitdir").write_text(str(root / ".git") + "\n", encoding="utf-8")
        (meta / "commondir").write_text("../..\n", encoding="utf-8")
        (root / ".git").write_text(f"gitdir: {meta}\n", encoding="utf-8")
    return main, wt, other


def test_guard_discovers_and_protects_other_worktrees(worktrees, tmp_path):
    main, wt, other = worktrees
    assert related_roots(wt) == [real(main), real(other)]
    for bad in (
        main / "data" / "processed" / "u",
        main / "results",
        other / "docs" / "x",
        other / "scratch",
        main / "src",
    ):
        with pytest.raises(OutputGuardError):
            assert_output_safe(bad, repo_root=wt)
    assert_output_safe(tmp_path / "elsewhere" / "out", repo_root=wt)  # 무관한 경로는 허용
    with pytest.raises(OutputGuardError):
        assert_output_safe(wt / "docs" / "x", repo_root=wt)  # 자기 worktree 보호 경로


def test_guard_refuses_linked_artifacts_and_logs_dirs(fake_repo, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    if not make_dir_link(out / "artifacts", fake_repo / "data" / "processed"):
        pytest.skip("링크 생성 불가 환경")
    with pytest.raises(OutputGuardError):
        process_paths([write(tmp_path, "a.txt", "x")], PipelineConfig(), out, repo_root=fake_repo)
    assert list((fake_repo / "data" / "processed").iterdir()) == []
    out2 = tmp_path / "out2"
    out2.mkdir()
    if make_dir_link(out2 / "logs", fake_repo / "docs"):
        with pytest.raises(OutputGuardError):
            process_paths(
                [write(tmp_path, "b.txt", "x")], PipelineConfig(), out2, repo_root=fake_repo
            )
        assert list((fake_repo / "docs").iterdir()) == []


def test_safe_write_refuses_link_files_and_escapes(tmp_path):
    out = tmp_path / "out"
    art = ensure_subdir(out, "artifacts") if out.mkdir() is None else None
    target = tmp_path / "victim.txt"
    target.write_text("keep", encoding="utf-8")
    link = art / "chunks.jsonl"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("파일 심볼릭 링크 생성 불가 환경")
    with pytest.raises(OutputGuardError):
        safe_write(link, b"overwritten", out)
    assert target.read_text(encoding="utf-8") == "keep"
    with pytest.raises(OutputGuardError):
        safe_write(tmp_path / "elsewhere" / "x.json", b"{}", out)


def test_ensure_subdir_creates_normal_dirs(tmp_path):
    out = tmp_path / "o"
    out.mkdir()
    assert ensure_subdir(out, "artifacts").is_dir() and ensure_subdir(out, "artifacts").is_dir()
