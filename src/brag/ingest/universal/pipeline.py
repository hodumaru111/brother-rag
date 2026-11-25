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
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from brag.ingest.universal import metadata as meta
from brag.ingest.universal.chunker import ChunkPolicy, chunk_document
from brag.ingest.universal.dedup import consolidate_documents, mark_exact_duplicates
from brag.ingest.universal.detector import read_and_detect, read_verified_bytes
from brag.ingest.universal.event_log import EventLog, Stopwatch, sanitize_message
from brag.ingest.universal.fallback import FallbackPolicy, run_chain
from brag.ingest.universal.guard import (  # noqa: F401  (OutputGuardError·find_repo_root 재노출)
    OutputGuardError,
    assert_output_safe,
    ensure_subdir,
    find_repo_root,
    safe_write,
)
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
from brag.ingest.universal.pdf_chunker import blocks_for_validation
from brag.ingest.universal.pdf_pipeline import PdfPolicy, extract_pdf
from brag.ingest.universal.registry import ParserRegistry, default_registry
from brag.ingest.universal.validator import (
    scan_flags,
    validate_batch_uids,
    validate_chunks,
    validate_pdf_source,
    validate_source,
    validation_status,
)

REPORT_SCHEMA = "universal-ingest-report/1"


@dataclass
class PipelineConfig:
    limits: Limits = field(default_factory=Limits)
    policy: ChunkPolicy = field(default_factory=ChunkPolicy)
    fallback: FallbackPolicy = field(default_factory=FallbackPolicy)
    allow_unknown_permission: bool = False
    allow_degraded: bool = False  # 구조 손실(DEGRADED) 복구본도 indexable 로 허용(기본 보류)
    accept_guessed_encoding: bool = False  # 추정 인코딩(CP949 등)을 확정으로 받아들임(기본 검수)
    csv_header: str = "auto"  # auto | yes | no
    manifest: dict[str, dict[str, dict[str, Any]]] | None = None
    registry: ParserRegistry = field(default_factory=default_registry)
    pdf: PdfPolicy = field(default_factory=lambda: PdfPolicy(detect_tables=False))
    pdf_factories: Any = None  # 테스트용: (primary_factory, fallback_factory) 주입


@dataclass
class BatchSummary:
    run_id: str
    results: list[DocResult]
    artifacts_dir: Path
    log_path: Path | None
    counts: dict[str, int]
    chunks_sha256: str
    log_violations: int = 0  # 로그 필드 허용값 위반 수(정상 실행은 0)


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
    recovery: dict[str, Any] | None = None,
    degraded: bool = False,
    pdf: dict[str, Any] | None = None,
    incomplete: list[str] | None = None,
) -> DocResult:
    sha = detection.sha256 if detection else None
    entry = meta.lookup(cfg.manifest, name, sha)
    doc: SourceDocument = meta.build_source_document(
        file_name=name, detection=detection, text=text, parsed=parsed, entry=entry, status=status
    )
    codes = {p.code for p in problems}
    perm = doc.permission["status"]
    encoding_unverified = "ENCODING_ASSUMED" in codes and not cfg.accept_guessed_encoding
    review = (
        bool(codes & {"PII_SUSPECTED", "SECRET_SUSPECTED"})
        or perm == "restricted"
        or encoding_unverified
    )
    if review and status in (Status.OK, Status.RECOVERED, Status.DEGRADED):
        status = Status.REVIEW_REQUIRED  # 사람 검수 필요: 색인 보류, 사유는 exclusion_reasons
    doc.status = status.value
    reasons: list[str] = []
    if status in (Status.FAILED, Status.UNSUPPORTED, Status.SKIPPED, Status.NEEDS_OCR):
        reasons.append(f"status_{status.value.lower()}")
    if incomplete:  # 일부 쪽을 얻지 못함: --allow-degraded 로도 풀리지 않는다
        reasons.append("incomplete_pages")
        reasons.extend(incomplete)
    if degraded and not cfg.allow_degraded:
        reasons.append("structure_degraded")
    if "PII_SUSPECTED" in codes:
        reasons.append("pii_suspected")
    if "SECRET_SUSPECTED" in codes:
        reasons.append("secret_suspected")
    if encoding_unverified:
        reasons.append("encoding_unverified")
    if perm == "restricted" or (perm != "permitted" and not cfg.allow_unknown_permission):
        reasons.append(f"permission_{perm}")
    doc.exclusion_reasons = reasons
    if pdf:
        doc.pdf = pdf
    if recovery:
        doc.recovery = {**recovery, "review_required": status is Status.REVIEW_REQUIRED}
    doc.indexable = not reasons
    doc.fallback_used = fallback_used
    doc.fallback_reason = fallback_reason
    doc.validation_status = v_status
    doc.problems = _problem_dicts(problems)
    for c in chunks:
        c.indexable = doc.indexable and c.role != "parent"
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


def _hints(det: Detection, cfg: PipelineConfig) -> dict[str, str]:
    hints = {"csv_header": cfg.csv_header}
    if det.declared_ext == ".tsv":
        hints["delimiter"] = "\t"  # 선언된 TSV 는 탭만 검사(다른 구분자로 추정하지 않음)
    return hints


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
    if any(r.startswith("encoding_assumed") for r in det.reasons):
        problems.append(
            Problem("ENCODING_ASSUMED", "warning", "인코딩이 확정이 아닌 추정(검수 필요)")
        )
    if det.ext_mismatch:
        problems.append(
            Problem(
                "EXT_MISMATCH", "warning", "확장자와 내용이 맞지 않음: " + ", ".join(det.reasons)
            )
        )
    if det.status is DetectStatus.OK and det.format == "pdf":
        return _process_pdf(path, name, det, doc_id, problems, cfg, log, sw)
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
        ParseContext(doc_id, cfg.limits, _hints(det, cfg)),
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
    recovery: dict[str, Any] = {}
    if outcome.fallback_used:
        recovery = {
            "original_parser": outcome.original_parser,
            "fallback_parser": outcome.fallback_parser,
            "reason": outcome.fallback_reason,
            "structure_loss": outcome.structure_loss,
        }
        if outcome.structure_loss:
            problems.append(
                Problem(
                    "STRUCTURE_LOSS",
                    "warning",
                    "대체 파서로 텍스트는 복구했으나 구조 손실: "
                    + ",".join(outcome.structure_loss),
                    len(outcome.structure_loss),
                )
            )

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
        log,
        cfg,
        name=name,
        status=outcome.status,
        detection=det,
        error_type=None,
        recovery=recovery,
        degraded=outcome.status is Status.DEGRADED,
        **empty,
    )


def _pdf_totals(results: list[DocResult]) -> dict[str, int]:
    totals: Counter[str] = Counter()
    for r in results:
        for k, v in (r.document.pdf.get("page_stats", {}) if r.document else {}).items():
            totals[k] += v
    return dict(sorted(totals.items()))


def _process_pdf(
    path: Path,
    name: str,
    det: Detection,
    doc_id: str,
    problems: list[Problem],
    cfg: PipelineConfig,
    log: EventLog,
    sw: Stopwatch,
) -> DocResult:
    """PDF: 쪽 단위 추출(Primary→Fallback) → 검증 → 전략별 청킹 → 검증. 쪽·구조 손실은 상태로 남긴다."""
    base: dict[str, Any] = dict(
        text=None,
        parsed=None,
        chunks=[],
        problems=problems,
        attempts=[],
        fallback_used=False,
        fallback_reason=None,
        v_status="NOT_RUN",
        sw=sw,
    )
    data = read_verified_bytes(path, det.sha256 or "")
    if data is None:  # 감지 이후 파일이 바뀌었거나 읽을 수 없음
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            detection=det,
            error_type="file_unreadable",
            **base,
        )
    ex = extract_pdf(data, doc_id, det.sha256 or "", cfg.limits, cfg.pdf, log, cfg.pdf_factories)
    if ex.parsed is None:
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            detection=det,
            error_type=ex.error_type or "corrupt",
            **base,
        )
    parsed = ex.parsed
    texts = parsed.meta.get("page_texts", {})
    base.update(
        text="\n\n".join(texts.values()) or None,
        parsed=parsed,
        fallback_used=ex.stats["pages_fallback_attempted"] > 0,
        fallback_reason=next((p.reason for p in ex.pages if p.fallback_attempted), None),
    )
    details = ex.details()
    details["tables_enabled"] = cfg.pdf.detect_tables
    details["chunk_strategy"] = cfg.policy.pdf_strategy
    recovery: dict[str, Any] = {}
    if ex.stats["pages_fallback_attempted"]:
        flags = sorted({f for p in ex.pages for f in p.flags if f != "fallback_page"})
        recovery = {
            "original_parser": {"name": parsed.parser_name, "version": parsed.parser_version},
            "fallback_parser": {
                "name": "pdfplumber",
                "version": next(
                    (
                        p.extract.parser_version
                        for p in ex.pages
                        if p.extract and p.extract.parser == "pdfplumber"
                    ),
                    "",
                ),
            },
            "reason": base["fallback_reason"],
            "structure_loss": flags,
        }
    sw_val = Stopwatch()
    page_count = ex.stats["pages_total"]
    problems += validate_pdf_source(parsed, page_count)
    for rec in details["pages"]:
        if rec["status"] in ("NEEDS_OCR", "FAILED", "DEGRADED"):
            problems.append(Problem("PAGE_" + rec["status"], "warning", "쪽 단위 추출 상태", 1))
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
    base["problems"] = problems
    common = dict(
        detection=det,
        recovery=recovery,
        degraded=ex.degraded,
        pdf=details,
        incomplete=ex.incomplete_reasons,
    )
    if ex.status in (Status.NEEDS_OCR, Status.FAILED, Status.SKIPPED):
        return _finish(
            log, cfg, name=name, status=ex.status, error_type=ex.error_type, **{**base, **common}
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
    blocks, exclude = blocks_for_validation(parsed, cfg.policy)
    problems += validate_chunks(blocks, chunks, cfg.policy.max_chars, exclude)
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
    base.update(problems=problems, v_status=v_status)
    if v_status == "FAIL":
        return _finish(
            log,
            cfg,
            name=name,
            status=Status.FAILED,
            error_type="validation_failed",
            **{**base, **common, "chunks": [], "recovery": {}},
        )
    for c in chunks:
        extra = [k for k, n in scan_flags(c.text).items() if n]
        if extra:
            c.flags = sorted({*c.flags, *extra})
    base["chunks"] = chunks
    return _finish(log, cfg, name=name, status=ex.status, error_type=None, **{**base, **common})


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
    out_dir = out_dir.resolve()
    ensure_subdir(out_dir, "artifacts")
    ensure_subdir(out_dir, "logs")
    run_id = run_id or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:6]
    log_path = out_dir / "logs" / f"events-{run_id}.jsonl"
    log = EventLog(log_path, run_id, clock)
    started = (clock or (lambda: datetime.now(UTC)))().isoformat()
    log.emit("batch", "start", status="started", message=f"files={len(paths)}")

    results: list[DocResult] = []
    for p in sorted(paths, key=lambda p: (p.name, str(p.resolve()))):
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
        if results[-1].document:
            results[-1].document.source_instance_id = hashlib.sha256(
                str(p.resolve()).encode("utf-8")
            ).hexdigest()

    results.sort(key=lambda r: (r.file_name, r.document.source_sha256 if r.document else ""))
    consolidate_documents(results)
    all_chunks = [c for r in results for c in r.chunks]
    validate_batch_uids(all_chunks)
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
        "pdf": _pdf_totals(results),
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
    safe_write(art / "chunks.jsonl", chunks_bytes, out_dir)
    safe_write(art / "documents.jsonl", docs_bytes, out_dir)
    safe_write(
        art / "report.json",
        (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode(),
        out_dir,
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
        "log_violations": len(log.violations),
        "artifacts_sha256": {
            "chunks": report["chunks_sha256"],
            "documents": report["documents_sha256"],
        },
    }
    safe_write(
        out_dir / "logs" / f"run-{run_id}.json",
        (json.dumps(run_info, indent=2) + "\n").encode(),
        out_dir,
        overwrite=False,  # 이전 실행 기록을 덮어쓰지 않는다
    )
    return BatchSummary(
        run_id, results, art, log_path, dict(counts), report["chunks_sha256"], len(log.violations)
    )
