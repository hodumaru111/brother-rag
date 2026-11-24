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
import os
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
_COVER_MODEL = re.compile(r"(?<![A-Z0-9])(?:DCP|MFC|HL)-\s?[A-Z]?\d{3,4}[A-Z]*")
# 버튼 기호가 추출에서 아예 빠져 조사만 남은 흔적 (예: "또는 을 눌러", "표시되면 을 누르")
_SYMBOL_MISSING = re.compile(r"(?:또는|면|고)\s+[을를]\s*(?:누르|눌러)")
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
    # 표지 표기 그대로 (extract_models 의 원문 표기는 'XL' 같은 접미사를 자를 수 있어 따로 찾는다)
    cover = list(dict.fromkeys(re.sub(r"\s+", "", m) for m in _COVER_MODEL.findall(text)))
    targets = list(dict.fromkeys(m.code for m in extract_models(text) if m.code))
    outside = [c for c in cover if not any(code == c.upper() for code in targets)]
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


def decide_type(targets: list[str], requested: str | None) -> str:
    """문서 계열. 표지에 두 계열이 있으면 --type 과 무관하게 멈추고, --type 이 표지 계열과 다르면 멈춘다 (#93 A 리뷰)."""
    kinds = {TARGET_MODELS[m] for m in targets}
    if len(kinds) > 1:
        raise ValueError(
            f"표지에 두 계열의 대상 모델이 있습니다: {sorted(kinds)} "
            "(한 문서가 두 계열을 다루면 DocumentType 스키마 변경 절차가 필요합니다. --type 으로 우회하지 않습니다)"
        )
    if requested and kinds and requested not in kinds:
        raise ValueError(f"--type {requested} 이 표지 대상 모델 계열 {sorted(kinds)} 과 다릅니다")
    return requested or infer_type(targets)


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
        missing = _SYMBOL_MISSING.findall(text)
        bad = text.count("�")
        if hits or missing or bad:
            parts = []
            if hits:
                parts.append(f"기호→알파벳 의심 {len(hits)}곳 (예: {hits[0].strip()!r})")
            if missing:
                parts.append(f"기호 누락 의심 {len(missing)}곳 (예: {missing[0].strip()!r})")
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


def _exception_block(exc: dict | None) -> str:
    if not exc:
        return ""
    return (
        "\n**모델 지정 예외 (--models)** — 표지 범위와 다른 부분을 따로 검수\n"
        f"- 지정 모델: {', '.join(exc['models'])}\n"
        f"- 표지 대상 모델: {', '.join(exc['cover_targets']) or '없음'}\n"
        f"- 표지보다 넓힘: {', '.join(exc['added']) or '없음'} / "
        f"표지보다 좁힘: {', '.join(exc['dropped']) or '없음'}\n"
        f"- A 원문 확인 근거: {exc['evidence']}\n"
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
    model_exception: dict | None = None,
    index_meta_sha: str | None = None,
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
- 색인 메타 sha256: `{index_meta_sha or "없음"}` (승인 후 배포 재현 대조용)

## A 검수 요청
> 아래는 자동 추출한 **후보 플래그**다. 원문의 절별 모델 조건·그림·각주·기호 검수를 대체하지 않는다.
> 문서에 모델 언급이 없거나 추출에서 빠진 쪽도 원문으로 확인한다.
{_exception_block(model_exception)}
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


def resolve_models(doc_type: str, targets: list[str], explicit: list[str] | None) -> list[str]:
    """문서 태그 = 표지에서 확인된 그 계열 대상 모델. 없으면 멈춘다 (계열 전체로 넓히지 않음, #50 정책).

    explicit(--models)는 A 가 원문으로 확인한 모델을 직접 줄 때만 쓴다. 대상 모델이고 같은 계열이어야 한다.
    """
    if explicit:
        bad = [m for m in explicit if TARGET_MODELS.get(m) != doc_type]
        if bad:
            raise ValueError(
                f"--models 에 대상 모델이 아니거나 계열({doc_type})이 다른 모델: {bad}"
            )
        return [m for m in series_models(doc_type) if m in explicit]
    models = [m for m in series_models(doc_type) if m in targets]
    if not models:
        raise ValueError(
            f"표지에 {doc_type} 계열의 대상 모델이 없습니다 (범위 밖 형제 모델 전용 문서일 수 있음). "
            "A 가 적용 모델을 확인했다면 --models 로 지정하세요"
        )
    return models


class IndexInstall:
    """이번 실행 전용 임시 폴더에 새 색인을 만들고, 검증이 끝나면 설치한다. 실패하면 원래 색인으로 되돌린다.

    - new_dir 은 이번 실행의 고유 이름이라 이전 실행의 산출물을 건드리지 않는다
    - 기존 색인을 옮겼는지(moved_old)와 새 색인을 설치했는지(installed)를 따로 기록해 되돌린다
    - 이전 data/index.prev 는 이번 설치가 확정(commit)될 때만 바꾼다
    """

    def __init__(self, index_dir: Path, stamp: str) -> None:
        self.index_dir = index_dir
        self.new_dir = index_dir.with_name(f"index.new-{stamp}")
        self.old_tmp = index_dir.with_name(f"index.old-{stamp}")
        self.prev_dir = index_dir.with_name("index.prev")
        self.moved_old = False
        self.installed = False

    def install(self) -> None:
        if self.index_dir.exists():
            self.index_dir.rename(self.old_tmp)
            self.moved_old = True
        self.new_dir.rename(self.index_dir)
        self.installed = True

    def commit(self) -> None:
        if self.moved_old:
            if self.prev_dir.exists():
                shutil.rmtree(self.prev_dir)
            self.old_tmp.rename(self.prev_dir)
            self.moved_old = False

    def rollback(self) -> None:
        if self.installed:
            shutil.rmtree(self.index_dir, ignore_errors=True)
            self.installed = False
        if self.new_dir.exists():
            shutil.rmtree(self.new_dir, ignore_errors=True)
        if self.moved_old:
            self.old_tmp.rename(self.index_dir)
            self.moved_old = False


def finalize(index: IndexInstall, chunks_reuse: Path, chunks_prev: Path, had_chunks: bool) -> None:
    """검증 통과 후 이전 청크·색인을 .prev 로 확정한다 (Codex 리뷰).

    직전 .prev 쌍은 두 교체가 모두 끝날 때까지 이번 실행 전용 이름으로 보관한다. 교체 중 하나라도 실패하면
    이미 한 이름 바꾸기를 역순으로 되돌려 직전 .prev 쌍과 '되돌릴 수 있는 상태'(index.moved_old)를 그대로 둔다.
    이때 호출자의 rollback 이 활성 색인을 복구한다.
    """
    stamp = index.new_dir.name.removeprefix("index.new-")
    bak_chunks = chunks_prev.with_name(f"chunks.prev.bak-{stamp}.jsonl")
    bak_index = index.prev_dir.with_name(f"index.prev.bak-{stamp}")
    done: list[tuple[Path, Path]] = []

    def move(src: Path, dst: Path) -> None:
        src.rename(dst)
        done.append((src, dst))

    try:
        if had_chunks:
            if chunks_prev.exists():
                move(chunks_prev, bak_chunks)
            move(chunks_reuse, chunks_prev)
        if index.moved_old:
            if index.prev_dir.exists():
                move(index.prev_dir, bak_index)
            move(index.old_tmp, index.prev_dir)
    except BaseException:
        for src, dst in reversed(done):
            dst.rename(src)
        raise
    index.moved_old = False  # 확정: 이전 색인은 이제 .prev 에 있다
    # 확정 이후의 보관본 정리는 비치명적 후처리: 실패해도 예외를 올리지 않는다 (올리면 호출자가 확정된 색인을
    # 지우는데, 되돌릴 이전 색인은 이미 .prev 로 옮겨져 복구가 어긋난다, #93 A 리뷰)
    for bak in (bak_chunks, bak_index):
        try:
            if bak.is_dir():
                shutil.rmtree(bak)
            elif bak.exists():
                bak.unlink()
        except OSError as e:
            print(f"경고: 보관본 정리 실패 (수동으로 지워도 됨): {bak} ({e})", file=sys.stderr)


def restore_file(path: Path, old: bytes | None) -> None:
    """실행 전 내용으로 되돌린다. 원래 없던 파일이면 이번에 생긴 파일만 지운다."""
    if old is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(old)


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
    p.add_argument(
        "--models", help="A 가 확인한 적용 모델 (쉼표 구분). 표지에 대상 모델이 없을 때만"
    )
    p.add_argument(
        "--models-evidence", help="--models 의 A 원문 확인 근거 (쪽·사유). manifest note·PR 에 기록"
    )
    p.add_argument(
        "--collected-at",
        help="승인된 manifest 의 collected_at 을 그대로 쓸 때 (재등록 시 청크 SHA 재현용). 기본: 파일 수정 시각",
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
    explicit = [m.strip() for m in a.models.split(",") if m.strip()] if a.models else None
    if explicit and not (a.models_evidence or "").strip():
        raise SystemExit(
            "--models 는 A 의 원문 확인 근거가 필요합니다: --models-evidence 'p<쪽>: <사유>'"
        )
    try:
        doc_type = decide_type(targets, a.type)
        models = resolve_models(doc_type, targets, explicit)
    except ValueError as e:
        raise SystemExit(str(e)) from None
    # --models 가 표지 대상 범위와 다르면(확장·충돌) PR 에 명시해 A 가 따로 검수한다
    model_exception = (
        {
            "models": models,
            "cover_targets": targets,
            "added": [m for m in models if m not in targets],
            "dropped": [m for m in targets if m not in models],
            "evidence": a.models_evidence.strip(),
        }
        if explicit
        else None
    )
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
        "collected_at": a.collected_at
        or datetime.fromtimestamp(pdf.stat().st_mtime).astimezone().isoformat(timespec="seconds"),
        "page_citation_rule": f"page_start/page_end = PDF 페이지(1부터). 인쇄 쪽번호 = PDF 페이지 - printed_page_offset({a.printed_offset})",
        "note": (a.note + " | " if a.note else "")
        + f"make add-doc 으로 추가. 응답 document_id {response_id}. "
        + (
            f"모델은 --models 로 지정(A 원문 확인: {a.models_evidence.strip()}; 표지 대상 {', '.join(targets) or '없음'}). "
            if explicit
            else "표지 대상 모델만 문서 단위 태깅. "
        )
        + (
            "collected_at 은 승인된 manifest 값."
            if a.collected_at
            else "collected_at 은 로컬 파일 수정 시각."
        ),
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

    # 실패하면 되돌릴 상태 (이번 실행 전용 이름을 써서 이전 실행 산출물을 건드리지 않는다)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{os.getpid()}"
    chunks_reuse = CHUNKS.with_name(f"chunks.reuse-{stamp}.jsonl")
    chunks_prev = CHUNKS.with_name("chunks.prev.jsonl")
    index = IndexInstall(INDEX_DIR, stamp)
    raw_target = RAW_DIR / pdf.name
    copied = False
    old_chunks = CHUNKS.read_bytes() if CHUNKS.is_file() else None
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
        if old_chunks is not None:
            chunks_reuse.write_bytes(old_chunks)

        run([sys.executable, "-m", "brag.ingest.pipeline", "--config", "configs/base.yaml"])
        new_chunks = CHUNKS.read_bytes()
        check_prefix(old_chunks or b"", new_chunks)
        n_new = new_chunks.count(b"\n") - (old_chunks or b"").count(b"\n")
        chunks_sha = hashlib.sha256(new_chunks).hexdigest()

        if a.skip_index:
            index_note = (
                "만들지 않음 (`--skip-index`). **활성 청크와 활성 색인이 서로 다른 세대라 배포 불가** "
                "(`make release-data` 의 verify_vm_data 가 막음). 기존 `.prev` 쌍은 건드리지 않음. "
                "B 가 증분 색인을 만든 뒤 반영"
            )
        else:
            cmd = [
                sys.executable,
                "-m",
                "brag.retrieve.build_index",
                "--config",
                "configs/base.yaml",
                "--index-dir",
                str(index.new_dir),
            ]
            if (INDEX_DIR / "index_meta.json").is_file() and old_chunks is not None:
                cmd += ["--reuse-index", str(INDEX_DIR), "--reuse-chunks", str(chunks_reuse)]
            run(cmd)
            meta = json.loads((index.new_dir / "index_meta.json").read_text(encoding="utf-8"))
            index.install()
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
        # 모두 통과: 이전 청크·색인을 .prev 로 확정 (실패할 수 있는 단계를 먼저, 색인 확정은 맨 마지막)
        # --skip-index 면 색인이 바뀌지 않았으므로 .prev 쌍도 그대로 둔다 (서로 다른 세대 백업 방지, #93 A 리뷰)
        finalize(index, chunks_reuse, chunks_prev, old_chunks is not None and not a.skip_index)
        chunks_reuse.unlink(missing_ok=True)
    except BaseException:
        print("\n실패: manifest·설정·청크·색인을 실행 전 상태로 되돌립니다", file=sys.stderr)
        MANIFEST.write_text(manifest_text, encoding="utf-8")
        BASE_CONFIG.write_bytes(config_text.encode("utf-8"))
        restore_file(CHUNKS, old_chunks)
        chunks_reuse.unlink(missing_ok=True)
        index.rollback()
        if copied:
            raw_target.unlink(missing_ok=True)
        raise

    meta_path = INDEX_DIR / "index_meta.json"
    index_meta_sha = None if a.skip_index or not meta_path.is_file() else sha256_file(meta_path)
    body = pr_body(
        entry,
        response_id,
        n_new,
        chunks_sha,
        index_note,
        cover_out,
        notes,
        suspects,
        model_exception=model_exception,
        index_meta_sha=index_meta_sha,
    )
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
