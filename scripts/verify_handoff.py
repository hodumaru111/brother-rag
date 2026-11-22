"""A -> B/C 데이터 인수인계 검증 (읽기 전용).

    python scripts/verify_handoff.py [--chunks data/processed/chunks.jsonl] [--eval eval/dev_team.jsonl]
                                     [--manifest data/manifest.json] [--raw-dir data/raw] [--skip-pdf]

확인 항목 (하나라도 어긋나면 종료 코드 1, 모든 오류를 한 번에 출력한다)
[1] manifest 와 PDF
    - manifest 문서 항목의 필수 필드, document_id 유일, 모델 목록이 대상 모델이며 문서 계열과 일치
    - PDF 존재, SHA-256·파일 크기, 실제 쪽수 == manifest.pages (쪽수 확인은 pymupdf 필요)
    - PDF 가 없는 환경(B/C)은 --skip-pdf 로 명시해야 한다. --skip-pdf 는 **PDF 가 없는 문서만** 해시·쪽수
      검증을 생략한다(PDF 가 있으면 검증한다). 실제로 생략한 문서가 있을 때만 출력에 "생략"이 남는다.
[2] 청크 JSONL
    - 파일 존재, 0개 거부, CRLF·빈 줄 없음, Chunk 스키마, chunk_id 유일
    - chunk_id 의 문서·쪽 == document_id·page_start (형식 {document_id}:p{4자리 이상}:{seq 4자리 이상},
      서버 `brag.generate.store` 와 같은 규칙으로 문자열 **전체**가 일치해야 한다 — 끝의 줄바꿈·공백도 거부)
    - 줄 구분은 JSONL 규칙대로 LF 만 쓴다 (U+2028·U+2029·U+0085 는 줄바꿈이 아니다)
    - manifest 에 등록된 문서만, 1 <= page_start <= page_end <= 쪽수 (여러 쪽에 걸친 청크 허용)
    - 모든 쪽이 어떤 청크에는 덮여 있음 (누락 쪽 보고)
    - document_type·source_url·version 이 manifest 와 같음
    - 모델 태깅: 비어 있지 않고 중복 없음, manifest 대상 모델의 부분집합.
      v0 계약: model_tag_source=document 이면 문서 전체 모델과 같아야 한다 (좁히면 거짓 표기).
      v1: section/table_row/manual_fix 는 유효한 부분집합이면 허용한다 (임의로 넓히지 않는다).
[3] 평가셋
    - 파일 존재(--eval 을 직접 준 경우), 줄마다 EvalItem 형식 (오류 줄 번호 표시), qid 유일
    - gold_evidence 의 문서가 manifest 에 있고 쪽이 문서 범위 안이며, 그 쪽을 덮는 청크가 있고
      질문의 대상 모델이 그 쪽을 덮는 청크들의 태깅 **합집합**에 모두 들어 있음 (v1 에서 그 쪽이 모델별
      청크로 나뉘어도 통과한다. 한 청크에 모두 있을 필요는 없다)
- JSONL SHA-256 출력 (B/C 에게 전달할 때 같은 파일인지 확인)

이 검증이 보장하지 않는 것: 텍스트 추출 품질, 표·각주 누락, 모델 태깅이 원문과 맞는지(형식·계약만 검사),
평가셋 정답이 원문과 맞는지. PDF·청크는 커밋하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from pydantic import ValidationError

from brag.models import TARGET_MODELS
from brag.schemas import Chunk, EvalItem

ROOT = Path(__file__).resolve().parents[1]
MAX_SHOWN = 5
REQUIRED_DOC_KEYS = (
    "document_id",
    "document_type",
    "file_name",
    "sha256",
    "size_bytes",
    "pages",
    "models",
    "source_url",
    "version",
)
# 서버(`brag.generate.store._CHUNK_ID`)와 같은 패턴. 반드시 `.fullmatch()` 로 쓴다 (`^…$` + `.match()` 는
# 끝의 줄바꿈을 허용해 서버가 거부하는 ID 를 통과시킨다).
_CHUNK_ID = re.compile(r"(?P<doc>[^:]+):p(?P<page>\d{4,}):(?P<seq>\d{4,})")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _shown(items: list[str]) -> str:
    text = ", ".join(items[:MAX_SHOWN])
    return text + (f" 외 {len(items) - MAX_SHOWN}개" if len(items) > MAX_SHOWN else "")


def _ranges(pages: list[int]) -> str:
    """[1,2,3,7] -> '1-3, 7'"""
    out: list[str] = []
    start = prev = None
    for page in sorted(pages):
        if start is None:
            start = prev = page
        elif page == prev + 1:
            prev = page
        else:
            out.append(str(start) if start == prev else f"{start}-{prev}")
            start = prev = page
    if start is not None:
        out.append(str(start) if start == prev else f"{start}-{prev}")
    return _shown(out)


def _validation_message(exc: ValidationError) -> str:
    """오류 위치와 사유만 보여 준다 (입력 값=청크 본문은 출력하지 않는다)."""
    return "; ".join(f"{'.'.join(map(str, e['loc'])) or '-'}: {e['msg']}" for e in exc.errors()[:3])


# ───────────────────────── [1] manifest · PDF ─────────────────────────
def check_manifest(manifest: object) -> tuple[dict[str, dict], list[str], frozenset[str]]:
    """(통과한 문서, 오류, 형식 검사에서 떨어진 항목의 document_id). 마지막 값은 청크 검사가
    그 문서의 청크를 "미등록 문서"로 잘못 보고하지 않게 하는 데 쓴다."""
    errors: list[str] = []
    docs: dict[str, dict] = {}
    entries = manifest.get("documents") if isinstance(manifest, dict) else None
    if not isinstance(entries, list) or not entries:
        return docs, ["manifest 에 documents 목록이 없거나 비어 있다"], frozenset()
    for index, doc in enumerate(entries, start=1):
        if not isinstance(doc, dict):
            errors.append(f"manifest documents[{index}] 가 객체가 아니다")
            continue
        missing = [k for k in REQUIRED_DOC_KEYS if k not in doc]
        label = doc.get("document_id", f"documents[{index}]")
        if missing:
            errors.append(f"manifest {label}: 필수 필드 없음 {missing}")
            continue
        if doc["document_id"] in docs:
            errors.append(f"manifest document_id 중복: {doc['document_id']}")
            continue
        models = doc["models"]
        if not isinstance(doc["pages"], int) or doc["pages"] < 1:
            errors.append(f"manifest {label}: pages 는 1 이상의 정수여야 한다")
            continue
        if not isinstance(models, list) or not models or len(models) != len(set(models)):
            errors.append(f"manifest {label}: models 는 중복 없는 비어 있지 않은 목록이어야 한다")
            continue
        unknown = [m for m in models if m not in TARGET_MODELS]
        wrong = [
            m for m in models if m in TARGET_MODELS and TARGET_MODELS[m] != doc["document_type"]
        ]
        if unknown or wrong:
            errors.append(
                f"manifest {label}: 대상 10개 모델이 아니거나 문서 계열({doc['document_type']})과 "
                f"다른 모델 {unknown + wrong}"
            )
            continue
        docs[doc["document_id"]] = doc
    rejected = {
        d["document_id"]
        for d in entries
        if isinstance(d, dict) and isinstance(d.get("document_id"), str)
    } - set(docs)
    return docs, errors, frozenset(rejected)


def check_pdfs(docs: dict[str, dict], raw_dir: Path, skip: bool) -> tuple[list[str], int]:
    """(오류, 실제로 생략한 문서 수). --skip-pdf 는 PDF 가 없는 문서만 생략한다."""
    errors: list[str] = []
    skipped = 0
    for doc_id, doc in docs.items():
        path = raw_dir / doc["file_name"]
        if not path.is_file():
            if skip:
                skipped += 1
                print(f"  [생략] PDF 검증 생략(--skip-pdf): {doc_id} {path.name}")
            else:
                errors.append(
                    f"{doc_id}: PDF 없음 {path} (PDF 가 없는 환경이면 --skip-pdf 를 명시)"
                )
            continue
        problems: list[str] = []
        if sha256_of(path) != doc["sha256"]:
            problems.append("SHA-256 불일치")
        if path.stat().st_size != doc["size_bytes"]:
            problems.append("파일 크기 불일치")
        try:
            import pymupdf

            with pymupdf.open(path) as pdf:
                if len(pdf) != doc["pages"]:
                    problems.append(f"쪽수 불일치(manifest {doc['pages']}, PDF {len(pdf)})")
        except ImportError:
            problems.append("쪽수 확인에 pymupdf 가 필요하다 (pip install -e '.[ingest]')")
        except Exception as exc:  # noqa: BLE001 - 손상된 PDF 등은 원인만 알려 준다
            problems.append(f"PDF 를 열 수 없다({type(exc).__name__})")
        print(f"  [{'FAIL' if problems else 'PASS'}] {path.name} SHA-256·크기·쪽수")
        errors += [f"{doc_id}: PDF {p}" for p in problems]
    return errors, skipped


# ───────────────────────── [2] 청크 ─────────────────────────
def _read_lines(path: Path, what: str) -> tuple[list[str] | None, str | None, bytes]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, f"{what} 을 읽을 수 없다: {path} ({type(exc).__name__})", b""
    try:
        # str.splitlines() 는 U+2028·U+2029·U+0085 에서도 줄을 나눠 정상 청크를 오류로 만든다.
        # JSONL 의 줄 구분은 LF 뿐이므로 split("\n") 을 쓰고, 마지막 개행 뒤의 빈 조각만 버린다.
        lines = raw.decode("utf-8").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        return lines, None, raw
    except UnicodeDecodeError:
        return None, f"{what} 이 UTF-8 이 아니다: {path}", raw


def check_chunks(
    docs: dict[str, dict], chunks_path: Path, rejected_docs: frozenset[str] = frozenset()
) -> tuple[list[Chunk], list[str]]:
    errors: list[str] = []
    lines, problem, raw = _read_lines(chunks_path, "청크 파일")
    if problem:
        return [], [problem]
    if b"\r" in raw:
        errors.append("청크 JSONL에 CR(CRLF) 포함")
    chunks: list[Chunk] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            errors.append(f"{number}번째 줄이 비어 있다")
            continue
        try:
            chunks.append(Chunk.model_validate_json(line))
        except ValidationError as exc:
            errors.append(f"{number}번째 줄 스키마 오류: {_validation_message(exc)}")
    if not any(line.strip() for line in lines):
        errors.append("청크가 0개다 (빈 파일)")

    ids = [c.chunk_id for c in chunks]
    duplicated = sorted({i for i in ids if ids.count(i) > 1}) if len(ids) != len(set(ids)) else []
    if duplicated:
        errors.append(f"chunk_id 중복 {len(duplicated)}개: {_shown(duplicated)}")

    problems: dict[str, list[str]] = defaultdict(list)
    covered: dict[str, set[int]] = {d: set() for d in docs}
    count: dict[str, int] = dict.fromkeys(docs, 0)
    for c in chunks:
        doc = docs.get(c.document_id)
        if doc is None:
            if c.document_id in rejected_docs:  # 원인은 manifest 항목 오류이므로 그렇게 보고한다
                label = "manifest 항목 오류로 검증하지 못한 문서의 청크 (위 manifest 오류를 먼저 고친다)"
            else:
                label = "manifest 미등록 문서 (document_id 가 manifest 에 없음)"
            problems[label].append(f"{c.chunk_id}({c.document_id})")
            continue
        count[c.document_id] += 1
        parsed = _CHUNK_ID.fullmatch(c.chunk_id)
        if not parsed or parsed["doc"] != c.document_id or int(parsed["page"]) != c.page_start:
            problems[
                "chunk_id와 문서·시작 페이지 불일치 (chunk_id 의 문서·쪽 ≠ document_id·page_start)"
            ].append(f"{c.chunk_id}(document_id={c.document_id}, page_start={c.page_start})")
        if not 1 <= c.page_start <= c.page_end <= doc["pages"]:
            problems["범위 밖 페이지: 쪽 범위가 PDF 쪽수 밖 (1..문서 쪽수)"].append(
                f"{c.chunk_id}({c.page_start}-{c.page_end} / 1-{doc['pages']})"
            )
        else:
            covered[c.document_id].update(range(c.page_start, c.page_end + 1))
        for field in ("document_type", "source_url", "version"):
            if str(getattr(c, field)) != str(doc[field]):
                problems[f"{field} 이 manifest 와 다름"].append(c.chunk_id)
        models = c.applicable_models
        allowed = set(doc["models"])
        if len(models) != len(set(models)):
            problems["applicable_models 중복"].append(c.chunk_id)
        outside = sorted(set(models) - allowed)
        if outside:
            problems["applicable_models 에 manifest 대상 모델이 아닌 모델"].append(
                f"{c.chunk_id}{outside}"
            )
        elif c.model_tag_source == "document" and set(models) != allowed:
            problems["model_tag_source=document 인데 문서 전체 모델과 다름 (v0 계약)"].append(
                c.chunk_id
            )
    for label, items in problems.items():
        errors.append(f"{label} {len(items)}건: {_shown(items)}")

    for doc_id, doc in docs.items():
        missing = [p for p in range(1, doc["pages"] + 1) if p not in covered[doc_id]]
        print(
            f"  {doc_id}: 청크 {count[doc_id]}개, 페이지 {doc['pages'] - len(missing)}/{doc['pages']}"
        )
        if missing:
            errors.append(
                f"{doc_id}: 누락 페이지 {len(missing)}쪽 (청크가 덮지 않음): {_ranges(missing)}"
            )
    sources: dict[str, int] = defaultdict(int)
    for c in chunks:
        sources[c.model_tag_source] += 1
    print(f"  model_tag_source: {dict(sorted(sources.items()))}")
    print(f"  JSONL SHA-256: {hashlib.sha256(raw).hexdigest()}  ({len(chunks)}개)")
    return chunks, errors


# ───────────────────────── [3] 평가셋 ─────────────────────────
def check_eval(docs: dict[str, dict], chunks: list[Chunk], eval_path: Path) -> list[str]:
    errors: list[str] = []
    lines, problem, _ = _read_lines(eval_path, "평가셋 파일")
    if problem:
        return [problem]
    items: list[EvalItem] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip() or line.lstrip().startswith("//"):
            continue
        try:
            items.append(EvalItem.model_validate_json(line))
        except ValidationError as exc:
            errors.append(f"평가셋 {number}번째 줄 형식 오류: {_validation_message(exc)}")
    qids = [i.qid for i in items]
    for qid in sorted({q for q in qids if qids.count(q) > 1}):
        errors.append(f"평가셋 qid 중복: {qid}")

    by_doc: dict[str, list[Chunk]] = defaultdict(list)
    for c in chunks:
        by_doc[c.document_id].append(c)
    links = 0
    for item in items:
        for ev in item.gold_evidence:
            links += 1
            doc = docs.get(ev.document_id)
            if doc is None:
                errors.append(f"{item.qid}: gold 문서 '{ev.document_id}' 가 manifest 에 없다")
                continue
            if ev.page > doc["pages"]:
                errors.append(
                    f"{item.qid}: gold 페이지 {ev.document_id} p{ev.page} 가 문서 쪽수({doc['pages']}) 밖"
                )
                continue
            covering = [c for c in by_doc[ev.document_id] if c.page_start <= ev.page <= c.page_end]
            if not covering:
                errors.append(f"{item.qid}: 정답 페이지 청크 없음 {ev.document_id} p{ev.page}")
                continue
            tagged = {m for c in covering for m in c.applicable_models}
            absent = sorted(set(item.target_models) - tagged)
            if absent:
                errors.append(
                    f"{item.qid}: 대상 모델 {absent} 이 {ev.document_id} p{ev.page} 를 덮는 청크에 태깅되지 않음"
                )
    print(f"  평가 {len(items)}문항, 정답 페이지 {links}개 -> 청크 연결 확인")
    return errors


# ───────────────────────── main ─────────────────────────
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A -> B/C 인수인계 검증")
    parser.add_argument("--manifest", type=Path, default=ROOT / "data" / "manifest.json")
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--chunks", type=Path, default=ROOT / "data" / "processed" / "chunks.jsonl")
    parser.add_argument(
        "--eval",
        type=Path,
        default=None,
        help="평가셋 JSONL. 직접 지정하면 반드시 있어야 한다 (기본 eval/dev_team.jsonl 은 없으면 건너뜀)",
    )
    parser.add_argument(
        "--skip-pdf",
        action="store_true",
        help="PDF 가 없는 환경(B/C)용. PDF 가 없는 문서만 해시·쪽수 검증을 생략한다 (PDF 가 있으면 검증)",
    )
    args = parser.parse_args(argv)

    errors: list[str] = []
    try:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"  [FAIL] manifest 를 읽을 수 없다: {args.manifest} ({type(exc).__name__})")
        print("실패 1건")
        return 1

    print("[1] manifest·PDF")
    docs, manifest_errors, rejected_docs = check_manifest(manifest)
    errors += manifest_errors
    pdf_errors, skipped_pdfs = check_pdfs(docs, args.raw_dir, args.skip_pdf)
    errors += pdf_errors
    print("[2] 청크")
    chunks, chunk_errors = check_chunks(docs, args.chunks, rejected_docs)
    errors += chunk_errors
    eval_path = args.eval
    explicit = eval_path is not None
    if eval_path is None:
        eval_path = ROOT / "eval" / "dev_team.jsonl"
    if explicit or eval_path.is_file():
        print("[3] 평가셋 연결")
        errors += check_eval(docs, chunks, eval_path)
    else:
        print(f"[3] 평가셋 없음, 건너뜀: {eval_path}")
    for error in errors:
        print(f"  [FAIL] {error}")
    if errors:
        print(f"실패 {len(errors)}건")
        return 1
    # 실제로 PDF 검증을 생략한 문서가 있을 때만 알린다 (--skip-pdf 를 줘도 PDF 가 있으면 검증했다)
    print(
        f"통과 (PDF 해시·쪽수 검증 생략됨: {skipped_pdfs}개 문서, --skip-pdf)"
        if skipped_pdfs
        else "통과"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
