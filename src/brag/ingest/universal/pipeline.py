"""범용 수집 파이프라인: 감지 → 정규화 → 파싱(Fallback) → 검증 → 청킹 → 검증 → 기록.

- 파일 하나의 실패(예외 포함)가 배치를 멈추지 않는다.
- 산출물(`artifacts/`)은 입력과 정책만으로 결정되어 재현된다(시각·run_id·처리 시간 없음).
  비결정 정보는 `logs/` 의 이벤트 로그·`run.json` 에만 둔다.
- 운영 데이터 경로(`data/raw|processed|index`, `configs`, `src`, `eval`, `.git`)에는 쓰지 않는다.
- 운영 `brag.schemas`·검색·생성·API 모듈을 import 하지 않으며, 그쪽에서도 이 패키지를 쓰지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from brag.ingest.universal import metadata as meta
from brag.ingest.universal.chunker import ChunkPolicy, chunk_document
from brag.ingest.universal.dedup import mark_exact_duplicates
from brag.ingest.universal.detector import read_and_detect
from brag.ingest.universal.event_log import EventLog, Stopwatch, sanitize_message
from brag.ingest.universal.fallback import FallbackPolicy, run_chain
from brag.ingest.universal.limits import Limits
from brag.ingest.universal.models import (
    Detection,
    DetectStatus,
    DocResult,
    Problem,
    SourceDocument,
    Status,
)
from brag.ingest.universal.normalizer import normalize_text
from brag.ingest.universal.parsers.base import ParseContext
from brag.ingest.universal.registry import ParserRegistry, default_registry
from brag.ingest.universal.validator import (
    scan_flags,
    validate_chunks,
    validate_source,
    validation_status,
)

PROTECTED = ("data/raw", "data/processed", "data/index", "configs", "src", "eval", ".git")
REPORT_SCHEMA = "universal-ingest-report/1"


class OutputGuardError(Exception):
    pass


@dataclass
class PipelineConfig:
    limits: Limits = field(default_factory=Limits)
    policy: ChunkPolicy = field(default_factory=ChunkPolicy)
    fallback: FallbackPolicy = field(default_factory=FallbackPolicy)
    allow_unknown_permission: bool = False
    manifest: dict[str, dict[str, dict[str, Any]]] | None = None
    registry: ParserRegistry = field(default_factory=default_registry)


@dataclass
class BatchSummary:
    run_id: str
    results: list[DocResult]
    artifacts_dir: Path
    log_path: Path | None
    counts: dict[str, int]
    chunks_sha256: str


def find_repo_root() -> Path | None:
    for parent in Path(__file__).resolve().parents:
        if (parent / "pyproject.toml").is_file():
            return parent
    return None


def assert_output_safe(out_dir: Path, repo_root: Path | None = None) -> None:
    """운영 데이터·설정·소스 경로에 쓰는 것을 거부한다."""
    root = repo_root if repo_root is not None else find_repo_root()
    if root is None:
        return
    target = out_dir.resolve()
    for rel in PROTECTED:
        guarded = (root / rel).resolve()
        if target == guarded or guarded in target.parents:
            raise OutputGuardError(f"보호된 경로에는 출력할 수 없음: {rel}")


_STATUS_FOR_DETECT = {
    DetectStatus.EMPTY: Status.SKIPPED,
    DetectStatus.UNSUPPORTED: Status.UNSUPPORTED,
}


def _problem_dicts(problems: list[Problem]) -> list[dict[str, Any]]:
    return [asdict(p) for p in problems]


def _finish(
    log: EventLog,
    cfg: PipelineConfig,
    *,
    name: str,
    status: Status,
    detection: Detection | None,
    text: str | None,
    parsed: Any,
    chunks: list[Any],
    problems: list[Problem],
    attempts: list[dict[str, Any]],
    error_type: str | None,
    fallback_used: bool,
    fallback_reason: str | None,
    v_status: str,
    sw: Stopwatch,
) -> DocResult:
    sha = detection.sha256 if detection else None
    entry = meta.lookup(cfg.manifest, name, sha)
    doc: SourceDocument = meta.build_source_document(
        file_name=name, detection=detection, text=text, parsed=parsed, entry=entry, status=status
    )
    reasons: list[str] = []
    if status not in (Status.OK, Status.RECOVERED):
        reasons.append(f"status_{status.value.lower()}")
    codes = {p.code for p in problems}
    if "PII_SUSPECTED" in codes:
        reasons.append("pii_suspected")
    if "SECRET_SUSPECTED" in codes:
        reasons.append("secret_suspected")
    if doc.permission["status"] != "permitted" and not cfg.allow_unknown_permission:
        reasons.append(f"permission_{doc.permission['status']}")
    doc.exclusion_reasons = reasons
    doc.indexable = not reasons
    doc.fallback_used = fallback_used
    doc.fallback_reason = fallback_reason
    doc.validation_status = v_status
    doc.problems = _problem_dicts(problems)
    for c in chunks:
        c.indexable = doc.indexable
    chars = sum(c.char_count for c in chunks if c.role != "parent")
    log.emit(
        "document",
        "final",
        status=status.value,
        document_id=doc.doc_id,
        source_sha256=sha,
        parser=doc.parser.get("name"),
        parser_version=doc.parser.get("version"),
        error_type=error_type,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        latency_ms=sw.ms(),
        block_count=len(parsed.blocks) if parsed else None,
        chunk_count=len(chunks),
        character_count=chars,
        warning_count=sum(1 for p in problems if p.level == "warning"),
        validation_status=v_status,
    )
    return DocResult(name, status, detection, doc, chunks, error_type, attempts)


def process_file(path: str | Path, cfg: PipelineConfig, log: EventLog) -> DocResult:
    path = Path(path)
    name = path.name
    sw = Stopwatch()
    empty: dict[str, Any] = dict(
        text=None,
        parsed=None,
        chunks=[],
        problems=[],
        attempts=[],
        fallback_used=False,
        fallback_reason=None,
        v_status="NOT_RUN",
        sw=sw,
    )
    if not path.exists():
        log.emit("detect", "done", status="FAILED", error_type="file_not_found")
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            detection=None,
            error_type="file_not_found",
            **empty,
        )
    sw_detect = Stopwatch()
    try:
        det, raw_text = read_and_detect(path, cfg.limits)
    except OSError as exc:
        log.emit(
            "detect",
            "done",
            status="FAILED",
            error_type="file_unreadable",
            message=type(exc).__name__,
        )
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            detection=None,
            error_type="file_unreadable",
            **empty,
        )
    doc_id = meta.make_doc_id(det.sha256, name)
    log.emit(
        "detect",
        "done",
        status=det.status.value,
        document_id=doc_id,
        source_sha256=det.sha256,
        message="; ".join(det.reasons) or None,
        latency_ms=sw_detect.ms(),
        character_count=det.size_bytes,
        warning_count=1 if det.ext_mismatch else 0,
    )
    problems: list[Problem] = []
    if det.ext_mismatch:
        problems.append(
            Problem(
                "EXT_MISMATCH", "warning", "확장자와 내용이 맞지 않음: " + ", ".join(det.reasons)
            )
        )
    if det.status is not DetectStatus.OK or raw_text is None:
        status = _STATUS_FOR_DETECT.get(det.status, Status.FAILED)
        err = det.status.value.lower()
        empty["problems"] = problems
        return _finish(log, cfg, name=name, status=status, detection=det, error_type=err, **empty)

    sw_norm = Stopwatch()
    text = normalize_text(raw_text)
    log.emit(
        "normalize",
        "done",
        status="ok",
        document_id=doc_id,
        source_sha256=det.sha256,
        character_count=len(text),
        latency_ms=sw_norm.ms(),
    )
    empty.update(text=text, problems=problems)

    chain = cfg.registry.chain(det.format)
    if not chain:
        log.emit(
            "parse",
            "attempt",
            status="failed",
            document_id=doc_id,
            source_sha256=det.sha256,
            error_type="no_parser",
        )
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.UNSUPPORTED,
            detection=det,
            error_type="no_parser",
            **empty,
        )

    outcome = run_chain(
        chain,
        text,
        ParseContext(doc_id, cfg.limits),
        cfg.fallback,
        log,
        document_id=doc_id,
        sha=det.sha256,
    )
    empty.update(
        attempts=outcome.attempts,
        fallback_used=outcome.fallback_used,
        fallback_reason=outcome.fallback_reason,
    )
    if outcome.parsed is None:
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            detection=det,
            error_type=outcome.error_type,
            **empty,
        )
    parsed = outcome.parsed
    empty["parsed"] = parsed

    sw_val = Stopwatch()
    problems += validate_source(text, parsed.blocks, parsed.format_used)
    problems += [Problem("PARSER_WARNING", "warning", w) for w in parsed.warnings]
    log.emit(
        "validate",
        "source",
        status=validation_status(problems),
        document_id=doc_id,
        source_sha256=det.sha256,
        block_count=len(parsed.blocks),
        warning_count=sum(1 for p in problems if p.level == "warning"),
        latency_ms=sw_val.ms(),
    )

    sw_chunk = Stopwatch()
    chunks = chunk_document(doc_id, parsed, cfg.policy)
    log.emit(
        "chunk",
        "done",
        status="ok",
        document_id=doc_id,
        source_sha256=det.sha256,
        parser=parsed.parser_name,
        parser_version=parsed.parser_version,
        chunk_count=len(chunks),
        character_count=sum(c.char_count for c in chunks if c.role != "parent"),
        latency_ms=sw_chunk.ms(),
    )

    chunk_problems = validate_chunks(parsed.blocks, chunks, cfg.policy.max_chars)
    problems += chunk_problems
    v_status = validation_status(problems)
    log.emit(
        "validate",
        "chunks",
        status=v_status,
        document_id=doc_id,
        source_sha256=det.sha256,
        chunk_count=len(chunks),
        warning_count=sum(1 for p in problems if p.level == "warning"),
        validation_status=v_status,
    )
    empty.update(problems=problems, v_status=v_status)
    if v_status == "FAIL":
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            detection=det,
            error_type="validation_failed",
            **{**empty, "chunks": []},
        )
    for c in chunks:
        extra = [k for k, n in scan_flags(c.text).items() if n]
        if extra:
            c.flags = sorted({*c.flags, *extra})
    empty["chunks"] = chunks
    return _finish(
        log, cfg, name=name, status=outcome.status, detection=det, error_type=None, **empty
    )


def collect_inputs(inputs: list[Path], recursive: bool = False) -> list[Path]:
    """파일은 그대로, 디렉터리는 하위 파일(재귀 옵션)을 모은다. 이름순으로 고정한다."""
    found: list[Path] = []
    for item in inputs:
        if item.is_dir() and not item.is_symlink():
            it = item.rglob("*") if recursive else item.glob("*")
            found += [p for p in it if p.is_file() or p.is_symlink()]
        else:
            found.append(item)
    return sorted(found, key=lambda p: (p.name, str(p)))


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _jsonl(rows: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows).encode(
        "utf-8"
    )


def process_paths(
    paths: list[Path],
    cfg: PipelineConfig,
    out_dir: Path,
    *,
    run_id: str | None = None,
    clock: Any = None,
    repo_root: Path | None = None,
) -> BatchSummary:
    assert_output_safe(out_dir, repo_root)
    run_id = run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    log_path = out_dir / "logs" / f"events-{run_id}.jsonl"
    log = EventLog(log_path, run_id, clock)
    started = (clock or (lambda: datetime.now(UTC)))().isoformat()
    log.emit("batch", "start", status="started", message=f"files={len(paths)}")

    results: list[DocResult] = []
    for p in paths:
        try:
            results.append(process_file(p, cfg, log))
        except Exception as exc:  # 한 파일의 예기치 않은 오류가 배치를 멈추지 않는다
            log.emit(
                "document",
                "final",
                status=Status.FAILED.value,
                error_type="internal_error",
                message=f"{type(exc).__name__}: {sanitize_message(exc)}",
            )
            doc = meta.build_source_document(
                file_name=Path(p).name,
                detection=None,
                text=None,
                parsed=None,
                entry={},
                status=Status.FAILED,
            )
            doc.exclusion_reasons = ["status_failed", "internal_error"]
            results.append(DocResult(Path(p).name, Status.FAILED, None, doc, [], "internal_error"))

    results.sort(key=lambda r: (r.file_name, r.document.source_sha256 if r.document else ""))
    first_doc: dict[str, int] = {}
    for idx, r in enumerate(results):
        d = r.document
        if d and d.source_sha256 and r.status in (Status.OK, Status.RECOVERED):
            if d.source_sha256 in first_doc:
                d.duplicate_of = results[first_doc[d.source_sha256]].document.doc_id  # type: ignore[union-attr]
            else:
                first_doc[d.source_sha256] = idx
    all_chunks = [c for r in results for c in r.chunks]
    dup_chunks = mark_exact_duplicates(all_chunks)

    counts = Counter(r.status.value for r in results)
    doc_rows = []
    for r in results:
        row = r.document.to_dict() if r.document else {}
        row["error_type"] = r.error_type
        row["attempts"] = r.attempts
        doc_rows.append(row)
    chunk_rows = [c.to_dict() for c in all_chunks]
    chunks_bytes, docs_bytes = _jsonl(chunk_rows), _jsonl(doc_rows)

    problem_totals: Counter[str] = Counter()
    for r in results:
        for pr in r.document.problems if r.document else []:
            problem_totals[pr["code"]] += pr.get("count", 1)
    est = sum(int(c.est_tokens["value"]) for c in all_chunks if c.role != "parent")  # type: ignore[call-overload]
    report = {
        "schema": REPORT_SCHEMA,
        "files": len(results),
        "statuses": dict(sorted(counts.items())),
        "chunks_total": len(all_chunks),
        "chunks_indexable": sum(1 for c in all_chunks if c.indexable),
        "chars_total": sum(c.char_count for c in all_chunks if c.role != "parent"),
        "est_tokens_total": {"value": est, "method": "char_estimate_v1", "measured": False},
        "fallback": {
            "used": sum(1 for r in results if r.document and r.document.fallback_used),
            "recovered": counts.get(Status.RECOVERED.value, 0),
        },
        "exact_duplicate_chunks": dup_chunks,
        "problems": dict(sorted(problem_totals.items())),
        "chunks_sha256": hashlib.sha256(chunks_bytes).hexdigest(),
        "documents_sha256": hashlib.sha256(docs_bytes).hexdigest(),
    }
    art = out_dir / "artifacts"
    _write_atomic(art / "chunks.jsonl", chunks_bytes)
    _write_atomic(art / "documents.jsonl", docs_bytes)
    _write_atomic(
        art / "report.json",
        (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(),
    )

    log.emit(
        "batch",
        "end",
        status="finished",
        chunk_count=len(all_chunks),
        message=f"files={len(results)} " + " ".join(f"{k}={v}" for k, v in sorted(counts.items())),
    )
    run_info = {
        "run_id": run_id,
        "started_at": started,
        "ended_at": (clock or (lambda: datetime.now(UTC)))().isoformat(),
        "events": log.events[-1]["seq"],
        "artifacts_sha256": {
            "chunks": report["chunks_sha256"],
            "documents": report["documents_sha256"],
        },
    }
    _write_atomic(
        out_dir / "logs" / f"run-{run_id}.json", (json.dumps(run_info, indent=2) + "\n").encode()
    )
    return BatchSummary(run_id, results, art, log_path, dict(counts), report["chunks_sha256"])
