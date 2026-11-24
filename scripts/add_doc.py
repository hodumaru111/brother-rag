"""새 공식 PDF 를 데이터에 추가한다 (manifest·응답 문서 ID·청크·증분 색인·검증·PR 초안).

    python scripts/add_doc.py --pdf <PDF> --sha <공지 SHA-256> --pages <쪽수> --url <공식 출처 URL> [--dry-run]
    (make add-doc PDF=... SHA=... PAGES=... URL=...)

공지 규칙(BROTHER10-PUBLIC-v2): 응답 document_id = 원본 파일명에서 .pdf 를 뺀 값, 근거 쪽 = PDF 1부터.
Day-2 QSG 2종을 손으로 넣은 절차(#76)를 그대로 자동화한 것이다. 사람이 볼 것만 남긴다.

하는 일
1. 원본 대조: SHA-256·쪽수 (공지값과 다르면 멈춤), data/raw 로 복사
2. manifest 항목 초안: 표지(1쪽) 모델 → cover_models, 대상 10개 중 같은 계열만 models (문서 단위 태깅, #50 정책)
3. configs/base.yaml api.document_ids 에 응답 ID 추가
4. 청킹: 기존 청크 파일이 새 파일의 앞부분과 바이트까지 같은지 확인 (기존 청크 불변)
5. 증분 색인: 바뀌지 않은 청크 벡터는 재사용, 새 청크만 임베딩 (build_index --reuse-index)
6. 검증: verify_handoff, verify_vm_data
7. A 검수 목록과 PR 본문 초안 출력: 범위 밖 표지 모델, 쪽마다 다른 모델 조건, 기호 추출 의심

실패하면 manifest·설정·청크·색인을 실행 전 상태로 되돌린다. 커밋·push·VM 반영은 하지 않는다.
manifest·청킹은 A, 설정·색인은 B 소유 경로다: 결과 PR 에서 A·B 승인을 받는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from brag.models import TARGET_MODELS, extract_models  # noqa: E402

MANIFEST = ROOT / "data" / "manifest.json"
BASE_CONFIG = ROOT / "configs" / "base.yaml"
RAW_DIR = ROOT / "data" / "raw"
CHUNKS = ROOT / "data" / "processed" / "chunks.jsonl"
INDEX_DIR = ROOT / "data" / "index"

SERIES_LABEL = {"inkjet_manual": "잉크젯", "laser_manual": "흑백 레이저"}
_VERSION = re.compile(r"(D0[0-9A-Z]{3,}[0-9A-Z-]*)\s*KOR\s*버전\s*([0-9A-Z]+)")
_VERSION_SHORT = re.compile(r"KOR\s*버전\s*([0-9A-Z]+)")
# ▲▼▶◀ 같은 버튼 기호가 기호 글꼴 때문에 알파벳 a/b/c/d 로 추출된 흔적 (#91)
_SYMBOL_SUSPECT = re.compile(
    r"(?<![A-Za-z])[abcd]\s*(?:또는|or)\s*[abcd](?![A-Za-z])|(?<![A-Za-z0-9])[abcd]를\s*눌"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ───────────────────────── 순수 함수 (테스트 대상) ─────────────────────────
def cover_models(text: str) -> tuple[list[str], list[str], list[str]]:
    """표지 텍스트 → (표지 모델 전부(원문 표기), 대상 모델 코드, 범위 밖 모델). 순서 유지·중복 제거."""
    mentions = extract_models(text)
    cover = list(dict.fromkeys(m.raw for m in mentions))
    targets = list(dict.fromkeys(m.code for m in mentions if m.code))
    outside = list(dict.fromkeys(m.raw for m in mentions if not m.code))
    return cover, targets, outside


def infer_type(targets: list[str]) -> str:
    """대상 모델의 계열(document_type). 섞이면 스키마로 표현할 수 없어 멈춘다."""
    kinds = {TARGET_MODELS[m] for m in targets}
    if len(kinds) != 1:
        raise ValueError(
            f"표지 대상 모델의 계열이 하나가 아닙니다: {sorted(kinds) or '없음'} "
            "(두 계열을 함께 다루는 문서는 DocumentType 스키마 변경 절차가 필요, --type 으로 지정 가능)"
        )
    return kinds.pop()


def series_models(doc_type: str) -> list[str]:
    """그 계열의 대상 모델 전부 (TARGET_MODELS 순서)."""
    return [m for m, t in TARGET_MODELS.items() if t == doc_type]


def detect_version(pages: list[str]) -> str:
    for text in pages:
        m = _VERSION.search(text)
        if m:
            return f"{m[1]} KOR 버전 {m[2]}"
    for text in pages:
        m = _VERSION_SHORT.search(text)
        if m:
            return f"KOR 버전 {m[1]}"
    return "확인 필요"


def guess_title(first_page: str, doc_type: str) -> str:
    kind = "빠른 설정 가이드" if "빠른 설정 가이드" in first_page else "온라인 사용자 설명서"
    return f"{kind} ({SERIES_LABEL.get(doc_type, doc_type)})"


def default_ids(pdf_name: str) -> tuple[str, str]:
    """(내부 document_id, 응답 document_id). 응답 ID = 파일명에서 .pdf 를 뺀 값 (공지 규칙)."""
    stem = Path(pdf_name).stem
    return re.sub(r"[^a-z0-9]+", "_", stem.lower()).strip("_"), stem


def add_manifest_entry(manifest: dict, entry: dict) -> dict:
    docs = manifest["documents"]
    if any(d["document_id"] == entry["document_id"] for d in docs):
        raise ValueError(f"manifest 에 이미 있는 document_id: {entry['document_id']}")
    if any(d.get("sha256") == entry["sha256"] for d in docs):
        raise ValueError("manifest 에 같은 SHA-256 의 문서가 이미 있습니다")
    if any(d.get("file_name") == entry["file_name"] for d in docs):
        raise ValueError(f"manifest 에 같은 파일명이 이미 있습니다: {entry['file_name']}")
    return {**manifest, "documents": [*docs, entry]}


def add_document_id(config_text: str, doc_id: str, response_id: str) -> str:
    """configs/base.yaml 의 api.document_ids 블록 끝에 한 줄을 넣는다 (주석·서식 유지)."""
    lines = config_text.splitlines(keepends=True)
    try:
        start = next(i for i, ln in enumerate(lines) if ln.startswith("  document_ids:"))
    except StopIteration:
        raise ValueError("configs/base.yaml 에 api.document_ids 블록이 없습니다") from None
    end = start + 1
    while end < len(lines) and lines[end].startswith("    "):
        key = lines[end].strip().split(":", 1)[0]
        if key == doc_id:
            raise ValueError(f"api.document_ids 에 이미 있는 키: {doc_id}")
        if lines[end].split(":", 1)[1].strip().split("#")[0].strip() == response_id:
            raise ValueError(f"api.document_ids 에 이미 있는 응답 ID: {response_id}")
        end += 1
    newline = "\r\n" if lines[start].endswith("\r\n") else "\n"
    lines.insert(end, f"    {doc_id}: {response_id}{newline}")
    return "".join(lines)


def page_model_notes(pages: list[str], models: list[str]) -> list[str]:
    """쪽마다 언급된 대상 모델이 문서 태그와 다른 쪽 (A 가 절별 조건을 검수할 곳)."""
    notes = []
    for no, text in enumerate(pages, 1):
        mentioned = [m for m in models if m in {x.code for x in extract_models(text)}]
        if mentioned and set(mentioned) != set(models):
            notes.append(
                f"p{no}: 본문에 {', '.join(mentioned)} 만 언급 (문서 태그는 {len(models)}개 모델)"
            )
    return notes


def symbol_suspects(pages: list[str]) -> list[str]:
    """버튼 기호가 알파벳으로 추출된 듯한 쪽 (#91 유형)과 깨진 문자."""
    out = []
    for no, text in enumerate(pages, 1):
        hits = _SYMBOL_SUSPECT.findall(text)
        bad = text.count("�")
        if hits or bad:
            parts = []
            if hits:
                parts.append(f"기호→알파벳 의심 {len(hits)}곳 (예: {hits[0].strip()!r})")
            if bad:
                parts.append(f"깨진 문자 {bad}개")
            out.append(f"p{no}: " + ", ".join(parts))
    return out


def check_prefix(old: bytes, new: bytes) -> None:
    """새 청크 파일이 기존 파일로 시작하는지 (새 문서 청크는 manifest 순서상 맨 뒤에 붙는다)."""
    if not new.startswith(old):
        raise ValueError(
            "기존 청크가 바뀌었습니다 (새 청크 파일이 기존 파일로 시작하지 않음). 추가를 중단합니다"
        )


def pr_body(
    entry: dict,
    response_id: str,
    n_new: int,
    chunks_sha: str,
    index_note: str,
    cover_out: list[str],
    notes: list[str],
    suspects: list[str],
) -> str:
    def bullets(items: list[str], empty: str) -> str:
        return "\n".join(f"- {x}" for x in items) if items else f"- {empty}"

    return f"""## 무엇을 / 왜
새 공식 PDF `{entry["file_name"]}` 를 추가합니다 (응답 document_id `{response_id}`, PDF 1부터 쪽). `make add-doc` 으로 생성했습니다.

## 변경 (커밋 대상)
- `data/manifest.json`: `{entry["document_id"]}` 항목 ({entry["pages"]}쪽, `{entry["document_type"]}`, SHA `{entry["sha256"][:12]}…`) — **A 검수**
- `configs/base.yaml` `api.document_ids`: `{entry["document_id"]}: {response_id}` — **B 승인**

## 데이터 (커밋하지 않음)
- 청크: 새 청크 {n_new}개 추가, 기존 청크 바이트 불변, chunks sha256 `{chunks_sha}`
- 색인: {index_note}

## A 검수 요청
**모델 태그** (문서 단위, 대상 {len(entry["models"])}개: {", ".join(entry["models"])})
- 표지의 범위 밖 모델 (cover_models 에만 기록): {", ".join(cover_out) or "없음"}

**쪽별 모델 조건** (문서 태그와 다르게 일부 모델만 언급된 쪽)
{bullets(notes, "없음")}

**추출 품질** (버튼 기호·깨진 문자 의심)
{bullets(suspects, "없음")}

- 제목·버전·출처 URL 확인: `{entry["title"]}` / `{entry["version"]}` / {entry["source_url"]}

## 운영 반영 (머지 후, C)
`make release-data` — 코드·manifest 를 먼저 배포한 뒤 청크·색인을 동기화한다 (순서가 바뀌면 서버가 새 청크를 등록되지 않은 문서로 보고 시작을 거부함). 공식 채점 중에는 하지 않는다.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
"""


# ───────────────────────── 실행 ─────────────────────────
def run(cmd: list[str]) -> None:
    print("$", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, check=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="새 공식 PDF 추가 (manifest·문서 ID·청크·증분 색인·검증)"
    )
    p.add_argument("--pdf", type=Path, required=True)
    p.add_argument("--sha", required=True, help="공지의 SHA-256")
    p.add_argument("--pages", type=int, required=True, help="공지의 쪽수")
    p.add_argument("--url", required=True, help="공식 출처 URL")
    p.add_argument("--doc-id", help="내부 document_id (기본: 파일명 소문자·_)")
    p.add_argument("--response-id", help="응답 document_id (기본: 파일명에서 .pdf 뺀 값)")
    p.add_argument(
        "--type", choices=["inkjet_manual", "laser_manual"], help="기본: 표지 대상 모델 계열"
    )
    p.add_argument("--title")
    p.add_argument("--version")
    p.add_argument("--printed-offset", type=int, default=0)
    p.add_argument("--note", default="")
    p.add_argument("--report", type=Path, help="PR 본문 초안을 쓸 파일 (기본: 화면 출력)")
    p.add_argument("--dry-run", action="store_true", help="검사·초안만, 파일을 바꾸지 않음")
    p.add_argument("--skip-index", action="store_true", help="색인은 만들지 않음 (B 가 따로)")
    a = p.parse_args(argv)

    import pymupdf

    pdf = a.pdf.resolve()
    if not pdf.is_file():
        raise SystemExit(f"PDF 가 없습니다: {pdf}")
    actual = sha256_file(pdf)
    if actual != a.sha.lower():
        raise SystemExit(f"SHA-256 이 공지와 다릅니다: {actual}")
    with pymupdf.open(pdf) as doc:
        pages = [pg.get_text("text") for pg in doc]
        created = (doc.metadata or {}).get("creationDate", "")
    if len(pages) != a.pages:
        raise SystemExit(f"쪽수가 공지와 다릅니다: 실제 {len(pages)}, 공지 {a.pages}")

    cover, targets, cover_out = cover_models(pages[0])
    doc_type = a.type or infer_type(targets)
    models = [m for m in series_models(doc_type) if m in targets] or series_models(doc_type)
    if not [m for m in targets if TARGET_MODELS[m] == doc_type]:
        print("경고: 표지에 대상 모델이 없어 계열 전체 5개로 태깅합니다 (A 검수 필요)")
    doc_id, response_id = default_ids(pdf.name)
    doc_id, response_id = a.doc_id or doc_id, a.response_id or response_id
    entry = {
        "document_id": doc_id,
        "document_type": doc_type,
        "title": a.title or guess_title(pages[0], doc_type),
        "source_url": a.url,
        "version": a.version or detect_version(pages),
        "pdf_created": f"{created[2:6]}-{created[6:8]}-{created[8:10]}"
        if created.startswith("D:")
        else "확인 필요",
        "pages": len(pages),
        "printed_page_offset": a.printed_offset,
        "cover_models": cover,
        "models": models,
        "file_name": pdf.name,
        "sha256": actual,
        "size_bytes": pdf.stat().st_size,
        "collected_at": datetime.fromtimestamp(pdf.stat().st_mtime)
        .astimezone()
        .isoformat(timespec="seconds"),
        "page_citation_rule": f"page_start/page_end = PDF 페이지(1부터). 인쇄 쪽번호 = PDF 페이지 - printed_page_offset({a.printed_offset})",
        "note": (a.note + " | " if a.note else "")
        + f"make add-doc 으로 추가. 응답 document_id {response_id}. 표지 대상 모델만 문서 단위 태깅. collected_at 은 로컬 파일 수정 시각.",
    }
    notes = page_model_notes(pages, models)
    suspects = symbol_suspects(pages)

    manifest_text = MANIFEST.read_text(encoding="utf-8")
    config_text = BASE_CONFIG.read_text(encoding="utf-8")
    new_manifest = add_manifest_entry(json.loads(manifest_text), entry)
    new_config = add_document_id(config_text, doc_id, response_id)

    print(json.dumps(entry, ensure_ascii=False, indent=2))
    if a.dry_run:
        print(f"\n[dry-run] api.document_ids 에 추가할 줄: {doc_id}: {response_id}")
        print("[dry-run] 쪽별 모델 조건:", notes or "없음")
        print("[dry-run] 추출 의심:", suspects or "없음")
        return 0

    # 실패하면 되돌릴 상태
    chunks_prev = CHUNKS.with_name("chunks.prev.jsonl")
    index_new = INDEX_DIR.with_name("index.new")
    index_prev = INDEX_DIR.with_name("index.prev")
    raw_target = RAW_DIR / pdf.name
    copied = False
    old_chunks = CHUNKS.read_bytes() if CHUNKS.is_file() else b""
    swapped = False
    try:
        if raw_target.resolve() != pdf:
            if raw_target.exists() and sha256_file(raw_target) != actual:
                raise SystemExit(f"data/raw 에 같은 이름의 다른 파일이 있습니다: {raw_target}")
            if not raw_target.exists():
                shutil.copy2(pdf, raw_target)
                copied = True
        MANIFEST.write_text(
            json.dumps(new_manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        BASE_CONFIG.write_bytes(new_config.encode("utf-8"))
        if old_chunks:
            chunks_prev.write_bytes(old_chunks)

        run([sys.executable, "-m", "brag.ingest.pipeline", "--config", "configs/base.yaml"])
        new_chunks = CHUNKS.read_bytes()
        check_prefix(old_chunks, new_chunks)
        n_new = new_chunks.count(b"\n") - old_chunks.count(b"\n")
        chunks_sha = hashlib.sha256(new_chunks).hexdigest()

        if a.skip_index:
            index_note = "만들지 않음 (`--skip-index`). B 가 `make index` 또는 증분 색인으로 생성"
        else:
            if index_new.exists():
                raise SystemExit(
                    f"이전 실행의 {index_new} 가 남아 있습니다. 확인 후 지우고 다시 실행하세요"
                )
            cmd = [
                sys.executable,
                "-m",
                "brag.retrieve.build_index",
                "--config",
                "configs/base.yaml",
                "--index-dir",
                str(index_new),
            ]
            if (INDEX_DIR / "index_meta.json").is_file() and old_chunks:
                cmd += ["--reuse-index", str(INDEX_DIR), "--reuse-chunks", str(chunks_prev)]
            run(cmd)
            meta = json.loads((index_new / "index_meta.json").read_text(encoding="utf-8"))
            if index_prev.exists():
                shutil.rmtree(index_prev)
            if INDEX_DIR.exists():
                INDEX_DIR.rename(index_prev)
            index_new.rename(INDEX_DIR)
            swapped = True
            index_note = (
                f"{meta['chunk_count']}개, `{meta['embedding_model']}`, 재사용 {meta.get('reused', '?')} / "
                f"새 임베딩 {meta.get('embedded', '?')} (이전 색인은 data/index.prev)"
            )

        run([sys.executable, "scripts/verify_handoff.py"])
        if not a.skip_index:
            run(
                [
                    sys.executable,
                    "scripts/verify_vm_data.py",
                    "--config",
                    "configs/base.yaml",
                    "--expect-sha",
                    chunks_sha,
                ]
            )
    except BaseException:
        print("\n실패: manifest·설정·청크·색인을 실행 전 상태로 되돌립니다", file=sys.stderr)
        MANIFEST.write_text(manifest_text, encoding="utf-8")
        BASE_CONFIG.write_bytes(config_text.encode("utf-8"))
        if old_chunks:
            CHUNKS.write_bytes(old_chunks)
        if swapped:
            shutil.rmtree(INDEX_DIR, ignore_errors=True)
            index_prev.rename(INDEX_DIR)
        elif index_new.exists():
            shutil.rmtree(index_new, ignore_errors=True)
        if copied:
            raw_target.unlink(missing_ok=True)
        raise

    body = pr_body(entry, response_id, n_new, chunks_sha, index_note, cover_out, notes, suspects)
    if a.report:
        a.report.write_text(body, encoding="utf-8")
        print(f"\nPR 본문 초안: {a.report}")
    else:
        print("\n" + body)
    print(
        "다음: `make check` → docs/API.md 문서 ID 표 갱신 → 브랜치 커밋 → PR (A·B 승인) → 머지 후 `make release-data`"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
