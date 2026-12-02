"""A 담당: Brother PDF -> 페이지 단위 v0 Chunk JSONL.

실행:
    python -m brag.ingest.pipeline [--config configs/base.yaml]
    (--manifest / --raw-dir / --output 을 명시하면 설정보다 우선한다)

주의:
    PDF 원본과 생성된 JSONL은 Git에 커밋하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

import pymupdf
import yaml

from brag.ingest.glyphs import extract_page_text
from brag.schemas import Chunk

DEFAULT_MANIFEST = Path("data/manifest.json")
DEFAULT_RAW_DIR = Path("data/raw")
DEFAULT_OUTPUT = Path("data/processed/chunks.jsonl")


def calculate_sha256(path: Path) -> str:
    """PDF 파일의 SHA-256 해시를 계산한다."""
    digest = hashlib.sha256()

    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)

    return digest.hexdigest()


# PDF 글꼴 특수 기호에서 나오는 제어문자(0x02, 0x14 등). 줄바꿈·탭은 유지한다.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def clean_text(text: str) -> str:
    """추출 텍스트에서 제어문자만 제거하고 앞뒤 공백을 다듬는다. 내용은 바꾸지 않는다."""
    return _CONTROL_CHARS.sub("", text).strip()


def write_jsonl(chunks: list[Chunk], output: Path) -> None:
    """OS와 상관없이 같은 바이트가 나오도록 LF 줄바꿈으로 쓴다 (Windows CRLF 방지)."""
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as file:
        for chunk in chunks:
            file.write(chunk.model_dump_json() + "\n")
    tmp.replace(output)  # 중간에 실패해도 기존 출력이 깨지지 않게 교체


def sections_by_page(toc: list[list], page_count: int) -> dict[int, tuple[str, str | None]]:
    """PDF 목차(get_toc: [level, title, page])로 페이지마다 (section, section_path)를 구한다.

    - section: 그 페이지가 속한 가장 가까운 목차 항목의 제목 (시작 페이지 <= 페이지인 마지막 항목)
    - section_path: 'Home > 상위 > ... > section'. 최상위(문서 제목) 항목은 경로에서 뺀다.
    목차 항목은 페이지 경계에서 시작하므로 청크 경계(페이지)는 바뀌지 않는다.
    """
    entries = sorted(
        (
            (page, order, level, title.strip())
            for order, (level, title, page) in enumerate(toc)
            if 1 <= page <= page_count
        )
    )
    result: dict[int, tuple[str, str | None]] = {}
    stack: list[tuple[int, str]] = []  # 목차 순서대로 (level, title) 상위 경로
    index = 0
    current: tuple[str, str | None] | None = None
    for page in range(1, page_count + 1):
        while index < len(entries) and entries[index][0] <= page:
            _, _, level, title = entries[index]
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            names = [name for _, name in stack[1:]]  # 문서 제목(최상위) 제외
            current = (title, "Home > " + " > ".join(names) if names else None)
            index += 1
        if current is not None and current[0]:
            result[page] = current
    return result


def create_chunks(
    document: dict,
    raw_dir: Path,
) -> tuple[list[Chunk], list[int]]:
    """PDF 한 개를 읽어 텍스트가 있는 페이지마다 Chunk를 만든다."""

    document_id = document["document_id"]
    pdf_path = raw_dir / document["file_name"]

    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    # Manifest와 실제 PDF가 일치하는지 확인
    actual_hash = calculate_sha256(pdf_path)

    if actual_hash.lower() != document["sha256"].lower():
        raise ValueError(f"SHA-256 mismatch: {document_id}")

    if not document.get("source_url"):
        raise ValueError(f"Missing source_url: {document_id}")

    if not document.get("collected_at"):
        raise ValueError(f"Missing collected_at: {document_id}")

    chunks: list[Chunk] = []
    empty_pages: list[int] = []

    with pymupdf.open(pdf_path) as pdf:
        expected_pages = document["pages"]

        if len(pdf) != expected_pages:
            raise ValueError(
                f"Page count mismatch: {document_id} expected={expected_pages}, actual={len(pdf)}"
            )

        sections = sections_by_page(pdf.get_toc(), len(pdf))

        for page_index in range(len(pdf)):
            # PDF는 Python에서 0부터 접근하지만 인용 페이지는 1부터
            page_number = page_index + 1

            text = clean_text(extract_page_text(pdf[page_index]))

            if not text:
                empty_pages.append(page_number)
                continue

            section, section_path = sections.get(page_number, (None, None))

            # v0: 페이지당 청크 1개
            chunk = Chunk(
                chunk_id=f"{document_id}:p{page_number:04d}:0001",
                document_id=document_id,
                document_type=document["document_type"],
                applicable_models=document["models"],
                model_tag_source="document",
                title=document["title"],
                section=section,
                section_path=section_path,
                page_start=page_number,
                page_end=page_number,
                source_url=document["source_url"],
                version=document["version"],
                collected_at=document["collected_at"],
                chunk_type="text",
                text=text,
            )

            # Chunk(...) 생성 과정에서 기존 Pydantic 스키마 검증
            chunks.append(chunk)

    return chunks, empty_pages


def build_parser() -> argparse.ArgumentParser:
    """CLI 정의. Makefile(`make ingest`)이 넘기는 옵션과 같은 계약이다."""
    parser = argparse.ArgumentParser(description="Brother PDF page-level v0 chunking")
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="설정 YAML (예: configs/base.yaml). data.manifest, data.chunks 를 읽는다",
    )
    # 아래 세 옵션은 지정하지 않으면(None) 설정 → 기본값 순으로 정해진다. 명시하면 항상 우선한다.
    parser.add_argument("--manifest", type=Path, default=None, help=f"기본 {DEFAULT_MANIFEST}")
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=None,
        help=f"PDF 원본 폴더 (설정 파일에 항목이 없어 기본 {DEFAULT_RAW_DIR})",
    )
    parser.add_argument("--output", type=Path, default=None, help=f"기본 {DEFAULT_OUTPUT}")
    return parser


def _data_setting(cfg: dict, key: str, config_path: Path) -> Path:
    data = cfg.get("data")
    value = data.get(key) if isinstance(data, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"설정 파일 {config_path} 에 data.{key} 값이 없다 (문자열 경로 필요)")
    return Path(value)


def resolve_paths(args: argparse.Namespace) -> tuple[Path, Path, Path]:
    """(manifest, raw_dir, output). 우선순위: 명시한 CLI 옵션 > --config 의 data.* > 기본값.

    설정 파일에는 PDF 원본 폴더 항목이 없으므로 raw_dir 은 --raw-dir 또는 기본값만 쓴다.
    --config 를 줬는데 필요한 data.* 가 없으면 기본값으로 조용히 넘어가지 않고 오류로 멈춘다.
    """
    manifest, output = args.manifest, args.output
    if args.config is not None:
        from brag.config import load_config

        try:
            cfg = load_config(args.config)
        except FileNotFoundError:
            raise ValueError(f"설정 파일을 찾을 수 없다: {args.config}") from None
        except yaml.YAMLError as exc:
            raise ValueError(f"설정 파일을 읽을 수 없다: {args.config} ({exc})") from None
        if manifest is None:
            manifest = _data_setting(cfg, "manifest", args.config)
        if output is None:
            output = _data_setting(cfg, "chunks", args.config)
    return (
        manifest if manifest is not None else DEFAULT_MANIFEST,
        args.raw_dir if args.raw_dir is not None else DEFAULT_RAW_DIR,
        output if output is not None else DEFAULT_OUTPUT,
    )


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        manifest_path, raw_dir, output_path = resolve_paths(args)
    except ValueError as exc:
        parser.error(str(exc))  # 종료 코드 2, 사용법과 함께 원인을 표시

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    all_chunks: list[Chunk] = []

    for document in manifest["documents"]:
        chunks, empty_pages = create_chunks(
            document,
            raw_dir,
        )

        all_chunks.extend(chunks)

        print(
            f"[PASS] {document['document_id']}: "
            f"chunks={len(chunks)}, "
            f"empty_pages={len(empty_pages)}"
        )

        if empty_pages:
            print(f"  Empty page numbers: {empty_pages}")

    if not all_chunks:
        raise ValueError("No chunks generated")

    # 중복 ID 확인
    chunk_ids = [chunk.chunk_id for chunk in all_chunks]

    if len(chunk_ids) != len(set(chunk_ids)):
        raise ValueError("Duplicate chunk IDs found")

    # 검증 완료 후 JSONL 저장
    write_jsonl(all_chunks, output_path)

    print(f"[PASS] Total chunks: {len(all_chunks)}")
    print(f"[PASS] Output: {output_path}")
    print("[PASS] v0 chunking completed")


if __name__ == "__main__":
    main()
