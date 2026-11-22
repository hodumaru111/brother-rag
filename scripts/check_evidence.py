"""DEV 평가셋 gold_evidence ↔ 원본 PDF 자동 대조 (M9, 읽기 전용).

    python scripts/check_evidence.py [--manifest data/manifest.json] [--raw-dir data/raw]
                                     [--eval eval/dev_team.jsonl] [--format text|json]
                                     [--out 새파일.json] [--qid T-001 ...] [--verbose] [--strict]

종료 코드
  0  검사 완료 (MATCH·PARTIAL·NO_MATCH·UNVERIFIED 는 정보이며 실패가 아님)
  1  ERROR 가 있음 (manifest 에 등록된 PDF 가 없거나 SHA-256 이 다름 — 평가셋이 그 문서를
     참조하지 않아도 —, 잘못된 쪽 등). --strict 이면 NO_MATCH 도 1
  2  입력 오류 (파일 없음, 평가셋 형식 오류, 없는 qid, --out 경로 문제, pymupdf 미설치)
  3  내부 오류 (처리하지 못한 예외. 데이터 ERROR(1)와 구분된다 — 도구 결함이므로 알려 주세요)

평가셋·PDF 는 읽기만 한다. 결과 파일(--out)은 **아직 없는 새 파일**만 쓸 수 있다: 기존 파일·디렉터리는
거부하고, 폴더를 만들지 않으며, 원본 PDF 폴더에는 쓰지 않는다. 임시 파일에 먼저 쓴 뒤 하드 링크
(`os.link`)로 이름을 붙이므로 대상이 이미 있으면(검사 이후에 생긴 파일 포함) 원자적으로 거부되고,
쓰는 도중 실패해도 불완전한 파일이 남지 않는다. 하드 링크를 지원하지 않는 파일 시스템에서는
배타적 생성(`open(..., "x")`)으로 쓰고 실패하면 지운다. 결과는 `runs/` 나 임시 폴더에 두고 Git 에
올리지 않는다. 정답 여부를 판정하는 도구가 아니다.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from brag.evaluate.evidence_check import CheckStatus, render_text, run_check

ROOT = Path(__file__).resolve().parents[1]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="gold_evidence ↔ 원본 PDF 자동 대조 (읽기 전용)")
    parser.add_argument("--manifest", type=Path, default=ROOT / "data" / "manifest.json")
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--eval", type=Path, default=ROOT / "eval" / "dev_team.jsonl")
    parser.add_argument("--format", choices=["text", "json"], default="text", help="표준 출력 형식")
    parser.add_argument("--out", type=Path, help="JSON 결과를 저장할 새 파일 (이미 있으면 거부)")
    parser.add_argument("--qid", action="append", help="이 qid 만 검사 (여러 번 지정 가능)")
    parser.add_argument(
        "--verbose", action="store_true", help="문항별 사실(key_fact) 결과까지 출력"
    )
    parser.add_argument("--strict", action="store_true", help="NO_MATCH 가 있으면 종료 코드 1")
    return parser


def _fail(message: str) -> int:
    print(f"입력 오류: {message}", file=sys.stderr)
    return 2


def check_out_path(out: Path, raw_dir: Path) -> str | None:
    """--out 으로 쓸 수 있는 경로인지 확인한다. 문제가 있으면 이유를 돌려준다."""
    if out.is_symlink() or out.exists():
        kind = "디렉터리" if out.is_dir() else "파일"
        return f"--out 경로에 이미 {kind}가 있습니다: {out} (기존 것은 덮어쓰지 않습니다. 새 이름을 쓰세요)"
    parent = out.parent
    if not parent.is_dir():
        return f"--out 의 폴더가 없습니다: {parent} (폴더는 자동으로 만들지 않습니다)"
    if raw_dir.is_dir() and parent.resolve() == raw_dir.resolve():
        return "원본 PDF 폴더에는 결과를 쓰지 않습니다"
    return None


def _create_exclusive(out: Path, text: str) -> None:
    """하드 링크를 못 쓰는 파일 시스템용: 이미 있으면 FileExistsError, 쓰다 실패하면 우리가 만든 파일을 지운다."""
    file = open(out, "x", encoding="utf-8", newline="\n")  # noqa: SIM115 - 아래에서 닫는다
    try:
        with file:
            file.write(text)
    except BaseException:
        out.unlink(missing_ok=True)
        raise


def write_new_file(out: Path, text: str) -> None:
    """새 파일만 쓴다. 임시 파일에 먼저 쓴 뒤 `os.link` 로 이름을 붙인다: 대상이 이미 있으면(검사 이후에
    생긴 파일 포함) FileExistsError 가 나므로 기존 파일을 덮어쓰지 않는다. 임시 파일은 항상 지운다."""
    tmp = out.with_name(f".{out.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "x", encoding="utf-8", newline="\n") as file:
            file.write(text)
        try:
            os.link(tmp, out)
        except FileExistsError:
            raise
        except OSError:  # 하드 링크를 지원하지 않는 파일 시스템
            _create_exclusive(out, text)
    finally:
        tmp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Windows 콘솔(cp949)에서도 한글이 깨지지 않게
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):  # 재설정할 수 없는 스트림은 그대로 둔다
            pass
    args = build_parser().parse_args(argv)

    for label, path in (("manifest", args.manifest), ("평가셋", args.eval)):
        if not path.is_file():
            return _fail(f"{label} 파일이 없습니다: {path}")
    if not args.raw_dir.is_dir():
        return _fail(f"PDF 폴더가 없습니다: {args.raw_dir}")
    if args.out is not None:
        problem = check_out_path(args.out, args.raw_dir)
        if problem:
            return _fail(problem)

    try:
        report = run_check(args.manifest, args.raw_dir, args.eval, args.qid)
    except (ValueError, RuntimeError, json.JSONDecodeError, OSError) as exc:
        return _fail(str(exc))
    except Exception as exc:  # noqa: BLE001 - 데이터 ERROR(1)와 구분되는 내부 오류(3)
        print(f"내부 오류({type(exc).__name__}): {exc}", file=sys.stderr)
        return 3

    payload = json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n"
    if args.out is not None:
        try:
            write_new_file(args.out, payload)
        except OSError as exc:
            return _fail(f"결과 파일을 쓸 수 없습니다: {exc}")

    print(payload.rstrip("\n") if args.format == "json" else render_text(report, args.verbose))

    if report.has_error():
        return 1
    if args.strict and any(i.status == CheckStatus.NO_MATCH for i in report.items):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
