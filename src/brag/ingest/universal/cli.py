"""독립 실행 CLI: ``python -m brag.ingest.universal --input <파일|폴더>... --out <출력 폴더>``.

종료 코드: 0 = 실패 없음, 1 = 하나 이상 FAILED(`--strict` 면 UNSUPPORTED·SKIPPED 도), 2 = 인자·보호 가드 오류.
출력 폴더에는 `artifacts/`(재현 가능한 산출물)와 `logs/`(이벤트 로그·실행 정보)가 만들어진다.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from brag.ingest.universal.chunker import ChunkPolicy
from brag.ingest.universal.fallback import FallbackPolicy
from brag.ingest.universal.limits import Limits
from brag.ingest.universal.metadata import ManifestError, load_manifest
from brag.ingest.universal.pdf_pipeline import PdfPolicy
from brag.ingest.universal.pipeline import (
    OutputGuardError,
    PipelineConfig,
    collect_inputs,
    process_paths,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m brag.ingest.universal", description=__doc__)
    p.add_argument("--input", "-i", nargs="+", required=True, type=Path, help="파일 또는 폴더")
    p.add_argument(
        "--out", "-o", required=True, type=Path, help="출력 폴더(운영 데이터 경로는 거부)"
    )
    p.add_argument("--manifest", type=Path, help="출처·권한 manifest(JSON)")
    p.add_argument("--recursive", action="store_true", help="폴더를 재귀 탐색")
    p.add_argument("--max-bytes", type=int, default=Limits().max_bytes)
    p.add_argument("--target-chars", type=int, default=ChunkPolicy().target_chars)
    p.add_argument("--max-chars", type=int, default=ChunkPolicy().max_chars)
    p.add_argument("--overlap-chars", type=int, default=ChunkPolicy().overlap_chars)
    p.add_argument("--parent-child", action="store_true", help="Markdown 절 Parent-Child 청크")
    p.add_argument("--max-attempts", type=int, default=FallbackPolicy().max_attempts)
    p.add_argument(
        "--allow-unknown-permission",
        action="store_true",
        help="권한 미확인 문서도 indexable 로 표시(로컬 실험 전용)",
    )
    p.add_argument(
        "--allow-degraded",
        action="store_true",
        help="구조 손실(DEGRADED) 복구본도 indexable 로 표시(기본은 보류)",
    )
    p.add_argument(
        "--accept-guessed-encoding",
        action="store_true",
        help="추정 인코딩(CP949 등)을 확정으로 받아들임(기본은 REVIEW_REQUIRED)",
    )
    p.add_argument("--csv-header", choices=["auto", "yes", "no"], default="auto")
    p.add_argument(
        "--pdf-strategy",
        choices=["page", "section", "table_row", "parent_child"],
        default="page",
        help="PDF 청킹 전략",
    )
    p.add_argument("--max-pages", type=int, default=Limits().max_pages, help="PDF 쪽 수 한도")
    tables = p.add_mutually_exclusive_group()
    tables.add_argument(
        "--pdf-tables", dest="pdf_tables", action="store_true", help="표 구조 추출 명시적 활성화"
    )
    tables.add_argument(
        "--no-pdf-tables", dest="pdf_tables", action="store_false", help="PDF 표 추출 끄기"
    )
    p.set_defaults(pdf_tables=False)
    p.add_argument(
        "--no-pdf-fallback", action="store_true", help="PDF 쪽 단위 대체 파서(pdfplumber) 끄기"
    )
    p.add_argument(
        "--strict",
        action="store_true",
        help="UNSUPPORTED·SKIPPED·DEGRADED·REVIEW_REQUIRED·NEEDS_OCR 도 실패로 종료",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        manifest = load_manifest(args.manifest) if args.manifest else None
        policy = ChunkPolicy(
            target_chars=args.target_chars,
            max_chars=args.max_chars,
            overlap_chars=args.overlap_chars,
            parent_child=args.parent_child,
            pdf_strategy=args.pdf_strategy,
        )
    except (ManifestError, ValueError) as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    cfg = PipelineConfig(
        limits=Limits(max_bytes=args.max_bytes, max_pages=args.max_pages),
        policy=policy,
        fallback=FallbackPolicy(max_attempts=args.max_attempts),
        allow_unknown_permission=args.allow_unknown_permission,
        allow_degraded=args.allow_degraded,
        accept_guessed_encoding=args.accept_guessed_encoding,
        csv_header=args.csv_header,
        pdf=PdfPolicy(fallback_enabled=not args.no_pdf_fallback, detect_tables=args.pdf_tables),
        manifest=manifest,
    )
    try:
        summary = process_paths(collect_inputs(args.input, args.recursive), cfg, args.out)
    except OutputGuardError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 2
    counts = summary.counts
    line = " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "처리한 파일 없음"
    print(f"run_id={summary.run_id} {line}")
    print(f"산출물: {summary.artifacts_dir}  로그: {summary.log_path}")
    bad = counts.get("FAILED", 0)
    if args.strict:
        bad += sum(
            counts.get(k, 0)
            for k in ("UNSUPPORTED", "SKIPPED", "DEGRADED", "REVIEW_REQUIRED", "NEEDS_OCR")
        )
    return 1 if bad else 0
