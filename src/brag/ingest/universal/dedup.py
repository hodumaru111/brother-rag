"""정확 중복 표시. **삭제하지 않는다**(출처 추적 보존). 근접 중복(n-gram)은 후속 단계(P4)."""

from __future__ import annotations

from brag.ingest.universal.models import UChunk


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
