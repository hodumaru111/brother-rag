"""정확 중복 표시. **삭제하지 않는다**(출처 추적 보존). 근접 중복(n-gram)은 후속 단계(P4)."""

from __future__ import annotations

import json
from collections import defaultdict

from brag.ingest.universal.models import DocResult, UChunk


def consolidate_documents(results: list[DocResult]) -> None:
    """Emit one deterministic content set; retain every source document's own policy.

    Mixed policy aliases remain blocked until an ACL-aware adapter can represent them.
    No permissions or provenance attributes are copied from another source.
    """
    groups: dict[str, list[DocResult]] = defaultdict(list)
    for result in results:
        if result.document and result.document.source_sha256:
            groups[result.document.source_sha256].append(result)
    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(
            key=lambda r: (not bool(r.chunks), r.file_name, r.document.source_instance_id or "")
        )
        representative = group[0]
        signatures = {
            json.dumps(
                [
                    r.document.permission,
                    r.document.status,
                    r.document.exclusion_reasons,
                    r.document.effective_format,
                    r.document.recovery,
                ],
                sort_keys=True,
            )
            for r in group
        }
        if len(signatures) != 1 or not all(r.document.indexable for r in group):
            for result in group:
                result.document.indexable = False
                result.document.exclusion_reasons = sorted(
                    {*result.document.exclusion_reasons, "duplicate_policy_blocked"}
                )
                for chunk in result.chunks:
                    chunk.indexable = False
        for alias in group[1:]:
            alias.document.duplicate_of = representative.document.doc_id
            alias.document.duplicate_of_instance_id = representative.document.source_instance_id
            alias.chunks = []


def mark_exact_duplicates(chunks: list[UChunk]) -> int:
    """같은 콘텐츠 SHA 의 두 번째 이후 청크에 `dup_of`(첫 청크 uid)와 `exact_duplicate` 플래그를 단다."""
    first: dict[str, str] = {}
    marked = 0
    for c in chunks:
        if c.role == "parent":
            continue  # 부모는 자식의 합이므로 자식끼리만 비교한다
        owner = first.setdefault(c.content_sha256, c.chunk_uid)
        if owner != c.chunk_uid:
            c.dup_of = owner
            if "exact_duplicate" not in c.flags:
                c.flags = sorted({*c.flags, "exact_duplicate"})
            marked += 1
    return marked
