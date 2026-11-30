"""출처·사용 권한(Provenance) 메타데이터. 제품·모델·쪽을 **추론하지 않는다**.

사용자가 제공한 manifest(JSON)에서 파일별 출처·권한을 읽는다. 권한 정보가 없으면 `unknown` 이며
기본적으로 색인 대상이 아니다(`--allow-unknown-permission` 으로 로컬 실험에서만 허용).

manifest 형식(예)::

    {"documents": [{"file_name": "a.md", "source_ref": "내부 문서 v2", "permission": "permitted",
                    "owner": "A", "collected_at": "2026-11-25"}]}

`sha256` 로 지정하면 파일 이름이 바뀌어도 맞는다. 알 수 없는 키는 무시한다.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from brag.ingest.universal.models import (
    Block,
    Detection,
    ParsedDocument,
    SourceDocument,
    Status,
)

PERMISSIONS = {"permitted", "restricted", "unknown"}


def make_doc_id(sha256: str | None, file_name: str) -> str:
    if sha256:
        return f"doc-{sha256[:16]}"
    return "unreadable-" + hashlib.sha256(file_name.encode("utf-8")).hexdigest()[:16]


class ManifestError(ValueError):
    pass


def load_manifest(path: Path) -> dict[str, dict[str, dict[str, Any]]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"manifest 를 읽을 수 없음: {type(exc).__name__}") from exc
    docs = data.get("documents") if isinstance(data, dict) else None
    if not isinstance(docs, list):
        raise ManifestError("manifest 에는 documents 배열이 필요함")
    by_name: dict[str, dict[str, Any]] = {}
    by_sha: dict[str, dict[str, Any]] = {}
    for entry in docs:
        if not isinstance(entry, dict):
            raise ManifestError("documents 항목은 객체여야 함")
        if "file_name" in entry:
            by_name[str(entry["file_name"])] = entry
        if "sha256" in entry:
            by_sha[str(entry["sha256"]).lower()] = entry
    return {"by_name": by_name, "by_sha": by_sha}


def lookup(
    manifest: dict[str, dict[str, dict[str, Any]]] | None, file_name: str, sha: str | None
) -> dict[str, Any]:
    if not manifest:
        return {}
    if sha and sha.lower() in manifest["by_sha"]:
        return manifest["by_sha"][sha.lower()]
    return manifest["by_name"].get(file_name, {})


def permission_of(entry: dict[str, Any]) -> dict[str, Any]:
    status = str(entry.get("permission", "unknown")).lower()
    note = entry.get("permission_note")
    if status not in PERMISSIONS:
        note, status = "invalid_permission_value", "unknown"
    return {"status": status, "owner": entry.get("owner"), "note": note}


def language_of(text: str) -> str:
    letters = [ch for ch in text if ch.isalpha()]
    if not letters:
        return "unknown"
    hangul = sum(1 for ch in letters if "가" <= ch <= "힣")
    ratio = hangul / len(letters)
    if ratio >= 0.5:
        return "ko"
    if ratio <= 0.05:
        return "en" if all(ch.isascii() for ch in letters) else "other"
    return "mixed"


def title_of(blocks: list[Block]) -> str | None:
    for b in blocks:
        if b.kind == "heading":
            return str(b.attrs.get("title") or b.text).strip()[:100] or None
    for b in blocks:
        if b.kind in ("paragraph", "list") and b.text.strip():
            return b.text.strip().splitlines()[0][:80]
    return None


def build_source_document(
    *,
    file_name: str,
    detection: Detection | None,
    text: str | None,
    parsed: ParsedDocument | None,
    entry: dict[str, Any],
    status: Status,
) -> SourceDocument:
    sha = detection.sha256 if detection else None
    blocks = parsed.blocks if parsed else []
    return SourceDocument(
        doc_id=make_doc_id(sha, file_name),
        source_sha256=sha or "",
        size_bytes=detection.size_bytes if detection else 0,
        detected_format=detection.format if detection else None,
        effective_format=parsed.format_used if parsed else None,
        declared_ext=detection.declared_ext if detection else Path(file_name).suffix.lower(),
        ext_mismatch=detection.ext_mismatch if detection else False,
        encoding=detection.encoding if detection else None,
        eol=detection.eol if detection else None,
        file_name=Path(file_name).name,
        source_ref=entry.get("source_ref"),
        permission=permission_of(entry),
        collected_at=entry.get("collected_at"),
        parser={"name": parsed.parser_name, "version": parsed.parser_version} if parsed else {},
        title=title_of(blocks),
        language=language_of(text) if text else None,
        line_count=len(text.split("\n")) if text else 0,
        status=status.value,
    )
