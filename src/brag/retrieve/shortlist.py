"""검색 순위를 보존하면서 LLM 재정렬에 보낼 후보만 줄인다."""

from __future__ import annotations

from brag.schemas import Chunk


def shortlist_chunks(chunks: list[Chunk], limit: int) -> list[Chunk]:
    """상위 후보를 유지하고, 가능한 한 각 문서의 첫 후보를 하나씩 포함한다.

    최종 검색 결과 자체는 바꾸지 않는다. 문서 수가 상한보다 많으면 검색 순위가
    앞선 문서만 보존한다. 같은 페이지의 서로 다른 표 행은 중복 제거하지 않는다.
    """
    if limit < 1:
        raise ValueError("LLM 재정렬 shortlist 상한은 1 이상이어야 합니다")
    if len(chunks) <= limit:
        return list(chunks)

    first_by_document: dict[str, int] = {}
    for index, chunk in enumerate(chunks):
        first_by_document.setdefault(chunk.document_id, index)
    reserved = set(sorted(first_by_document.values())[:limit])
    selected = set(reserved)
    for index in range(len(chunks)):
        if len(selected) >= limit:
            break
        selected.add(index)
    return [chunk for index, chunk in enumerate(chunks) if index in selected]
