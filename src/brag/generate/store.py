"""chunk_id → Chunk 조회 (역할 C).

검색(B)은 `RetrievalHit`(ID·점수만)을 돌려주므로, 생성 프롬프트에 넣을 본문과
응답 근거(evidence)의 제목·페이지·URL 은 여기서 찾는다.
본문은 프롬프트에만 쓰고 로그·API 응답에는 넣지 않는다 (AGENTS.md).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from pydantic import ValidationError

from brag.io import read_jsonl
from brag.schemas import Chunk

MAX_REPORTED = 5  # 오류 메시지에 보여 줄 청크 수

# schemas.Chunk 의 chunk_id 규칙: '{document_id}:p{page_start:04d}:{seq:04d}'
_CHUNK_ID = re.compile(r"(?P<doc>[^:]+):p(?P<page>\d{4,}):(?P<seq>\d{4,})")


def _check_id(c: Chunk) -> None:
    """chunk_id 가 자기 document_id·page_start 와 맞는지. 어긋나면 응답 ID 와 근거 페이지가 달라진다."""
    m = _CHUNK_ID.fullmatch(c.chunk_id)
    if m is None:
        raise ValueError(f"chunk_id 형식 오류 (doc:p0000:0000): {c.chunk_id}")
    if m["doc"] != c.document_id or int(m["page"]) != c.page_start:
        raise ValueError(
            f"chunk_id 와 document_id·page_start 불일치: {c.chunk_id} "
            f"(document_id={c.document_id}, page_start={c.page_start})"
        )


class ChunkStore:
    def __init__(self, chunks: Iterable[Chunk]) -> None:
        self._by_id: dict[str, Chunk] = {}
        for c in chunks:
            _check_id(c)
            if c.chunk_id in self._by_id:
                raise ValueError(f"중복 chunk_id: {c.chunk_id}")
            self._by_id[c.chunk_id] = c

    @classmethod
    def from_jsonl(cls, path: str | Path) -> ChunkStore:
        """A 의 chunks.jsonl 을 읽는다. 형식이 틀린 레코드가 있으면 몇 번째인지 알려 주고 멈춘다."""

        def parse() -> Iterable[Chunk]:
            for n, row in enumerate(read_jsonl(path), 1):
                fields = ""
                try:
                    chunk = Chunk.model_validate(row)
                except ValidationError as e:
                    # 오류 메시지에 본문이 섞이지 않도록 필드 위치·종류만 남긴다
                    fields = ", ".join(
                        f"{'.'.join(map(str, err['loc']))}({err['type']})" for err in e.errors()
                    )
                if fields:
                    # except 블록 밖에서 던져 본문(input_value)이 담긴 원래 예외가 연결되지 않게 한다
                    raise ValueError(f"{path}: {n}번째 청크 형식 오류: {fields}")
                yield chunk

        return cls(parse())

    def check_documents(self, pages: Mapping[str, int]) -> None:
        """모든 청크가 응답할 수 있는 문서(pages 의 키)에 속하고 페이지가 PDF 범위 안인지 확인.

        pages: {내부 document_id: PDF 총 페이지 수}. 범위를 벗어나면 evidence.pdf_page 가 틀리고,
        등록되지 않은 문서는 응답 document_id 로 바꿀 수 없어 근거에서 조용히 빠진다.
        """
        bad: list[str] = []
        for c in self._by_id.values():
            n = pages.get(c.document_id)
            if n is None:
                bad.append(f"{c.chunk_id}(등록되지 않은 문서)")
            elif not 1 <= c.page_start <= c.page_end <= n:
                bad.append(f"{c.chunk_id}(페이지 {c.page_start}-{c.page_end} / 1-{n})")
        if bad:
            shown = ", ".join(bad[:MAX_REPORTED])
            more = f" 외 {len(bad) - MAX_REPORTED}개" if len(bad) > MAX_REPORTED else ""
            raise ValueError(f"응답할 수 없는 청크 {len(bad)}개: {shown}{more}")

    def get(self, chunk_id: str) -> Chunk | None:
        return self._by_id.get(chunk_id)

    def footnotes(self, document_id: str) -> list[Chunk]:
        """문서의 각주 범례 청크(chunk_type=footnote). 동반 근거 검증(reason.footnote)용, 처음 부를 때 색인한다."""
        idx = self.__dict__.get("_footnotes")
        if idx is None:
            idx = {}
            for c in self._by_id.values():
                if c.chunk_type == "footnote":
                    idx.setdefault(c.document_id, []).append(c)
            self.__dict__["_footnotes"] = idx
        return idx.get(document_id, [])

    def __len__(self) -> int:
        return len(self._by_id)

    def __contains__(self, chunk_id: object) -> bool:
        return chunk_id in self._by_id
