"""A -> B/C 데이터 인수인계 검증 (읽기 전용).

    python scripts/verify_handoff.py [--chunks data/processed/chunks.jsonl] [--eval eval/dev_team.jsonl]

확인 항목
- manifest 의 PDF SHA-256·파일 크기 (PDF 가 없으면 건너뜀으로 표시)
- 청크 JSONL: 빈 파일 거부, Chunk 스키마, chunk_id 유일·문서/페이지 일치, 등록 문서의 v0 페이지 범위·누락, CRLF 없음
- 평가셋의 정답 페이지마다 청크가 존재하고, 대상 모델이 그 청크에 태깅됨
- JSONL 의 SHA-256 출력 (B/C 에게 전달할 때 같은 파일인지 확인)
PDF·청크는 커밋하지 않는다. 실패하면 종료 코드 1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from brag.schemas import Chunk, EvalItem

ROOT = Path(__file__).resolve().parents[1]
_CHUNK_ID = re.compile(r"(?P<doc>[^:]+):p(?P<page>[0-9]{4,}):[0-9]{4,}")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def check_pdfs(manifest: dict, raw_dir: Path) -> list[str]:
    errors: list[str] = []
    for doc in manifest["documents"]:
        path = raw_dir / doc["file_name"]
        if not path.is_file():
            print(f"  [SKIP] PDF 없음: {path.name}")
            continue
        ok = sha256_of(path) == doc["sha256"] and path.stat().st_size == doc["size_bytes"]
        print(f"  [{'PASS' if ok else 'FAIL'}] {path.name} SHA-256·크기")
        if not ok:
            errors.append(f"PDF 해시/크기 불일치: {path.name}")
    return errors


def check_chunks(manifest: dict, chunks_path: Path) -> tuple[list[Chunk], list[str]]:
    errors: list[str] = []
    raw = chunks_path.read_bytes()
    if b"\r" in raw:
        errors.append("청크 JSONL에 CR(CRLF) 포함")
    chunks: list[Chunk] = []
    for number, line in enumerate(raw.decode("utf-8").splitlines(), start=1):
        try:
            chunks.append(Chunk.model_validate_json(line))
        except ValueError as exc:
            errors.append(f"{number}번째 줄 스키마 오류: {str(exc).splitlines()[0]}")
    if not chunks:
        errors.append("청크가 0개입니다")
    ids = [c.chunk_id for c in chunks]
    if len(ids) != len(set(ids)):
        errors.append("chunk_id 중복")
    documents = {doc["document_id"] for doc in manifest["documents"]}
    for c in chunks:
        if c.document_id not in documents:
            errors.append(f"manifest 미등록 문서: {c.document_id} ({c.chunk_id})")
        parsed = _CHUNK_ID.fullmatch(c.chunk_id)
        if parsed is None or parsed["doc"] != c.document_id or int(parsed["page"]) != c.page_start:
            errors.append(f"chunk_id와 문서·시작 페이지 불일치: {c.chunk_id}")
    for doc in manifest["documents"]:
        mine = [c for c in chunks if c.document_id == doc["document_id"]]
        pages = {c.page_start for c in mine}
        expected_pages = set(range(1, doc["pages"] + 1))
        out_of_range = (pages | {c.page_end for c in mine}) - expected_pages
        if out_of_range:
            errors.append(f"{doc['document_id']}: 범위 밖 페이지 {sorted(out_of_range)[:5]}")
        missing = expected_pages - pages
        if missing:
            errors.append(
                f"{doc['document_id']}: 누락 페이지 {len(missing)}개 {sorted(missing)[:5]}"
            )
        print(f"  {doc['document_id']}: 청크 {len(mine)}개, 페이지 {len(pages)}/{doc['pages']}")
        for c in mine:
            if not c.source_url or c.applicable_models != doc["models"]:
                errors.append(f"{c.chunk_id}: source_url/applicable_models가 manifest와 다름")
                break
    print(f"  JSONL SHA-256: {hashlib.sha256(raw).hexdigest()}  ({len(chunks)}개)")
    return chunks, errors


def check_eval(chunks: list[Chunk], eval_path: Path) -> list[str]:
    errors: list[str] = []
    by_page = {(c.document_id, c.page_start): c for c in chunks}
    items = [
        EvalItem.model_validate_json(line)
        for line in eval_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("//")
    ]
    links = 0
    for item in items:
        for ev in item.gold_evidence:
            chunk = by_page.get((ev.document_id, ev.page))
            links += 1
            if chunk is None:
                errors.append(f"{item.qid}: 정답 페이지 청크 없음 {ev.document_id} p{ev.page}")
            elif item.target_models and not set(item.target_models) <= set(chunk.applicable_models):
                errors.append(f"{item.qid}: 대상 모델이 청크 {chunk.chunk_id}에 태깅되지 않음")
    print(f"  평가 {len(items)}문항, 정답 페이지 {links}개 -> 청크 연결 확인")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A -> B/C 인수인계 검증")
    parser.add_argument("--manifest", type=Path, default=ROOT / "data" / "manifest.json")
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--chunks", type=Path, default=ROOT / "data" / "processed" / "chunks.jsonl")
    parser.add_argument("--eval", type=Path, default=ROOT / "eval" / "dev_team.jsonl")
    args = parser.parse_args(argv)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    errors: list[str] = []
    print("[1] PDF")
    errors += check_pdfs(manifest, args.raw_dir)
    print("[2] 청크")
    chunks, chunk_errors = check_chunks(manifest, args.chunks)
    errors += chunk_errors
    if args.eval.is_file():
        print("[3] 평가셋 연결")
        errors += check_eval(chunks, args.eval)
    else:
        print(f"[3] 평가셋 없음, 건너뜀: {args.eval}")
    for error in errors:
        print(f"  [FAIL] {error}")
    print("통과" if not errors else f"실패 {len(errors)}건")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
