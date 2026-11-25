"""생성 근거의 임베딩 기반 문장 묶음 선택 (optimization.unit_select, 역할 C).

토큰 효율 가감점(#106) 대응, RECOMP 추출형 방식. 후보 조각 여러 개에서 질문과 의미가 가장 가까운 줄 묶음만
글자 예산 안에서 골라 생성에 넣는다. 같은 토큰으로 더 많은 조각을 훑는다.
- 줄 묶음 벡터는 색인할 때 미리 만든 파일(units.npz: chunk_id, 시작·끝 줄, 정규화 float16 벡터)에서 읽는다.
- 질문(과 하위 검색어) 벡터는 검색 단계와 같은 임베딩 모델로 만든다. 묶음 점수 = 질의 벡터들과의 최대 코사인.
- 고른 묶음은 조각 순위·줄 순서대로 잇고, 빠진 구간은 "…" 로 표시한다. chunk_id·쪽은 바꾸지 않는다(인용 그대로).
질문 내용으로 분기하지 않는다.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np

from brag.schemas import Chunk

GAP = "…"


class UnitIndex:
    def __init__(self, path: str | Path) -> None:
        data = np.load(path)
        self.vecs = data["vecs"].astype(np.float32)
        self.by_chunk: dict[str, list[tuple[int, int, int]]] = {}
        for row, (cid, s, e) in enumerate(
            zip(data["ids"], data["starts"], data["ends"], strict=True)
        ):
            self.by_chunk.setdefault(str(cid), []).append((row, int(s), int(e)))

    def select(
        self, chunks: Sequence[Chunk], query_vecs: Sequence[Sequence[float]], max_chars: int
    ) -> list[Chunk]:
        """chunks(순위순)에서 질의와 가까운 줄 묶음을 max_chars 안에서 골라, 고른 줄이 있는 조각만 돌려준다."""
        q = np.asarray(query_vecs, dtype=np.float32)
        q /= np.linalg.norm(q, axis=1, keepdims=True)
        cand: list[tuple[float, int, int, int]] = []  # (점수, 조각 순번, 시작, 끝)
        parsed: list[tuple[str, list[str]]] = []
        for n, c in enumerate(chunks):
            lines = [ln for ln in c.text.split("\n") if ln.strip()]
            head = lines[0] if lines and lines[0].startswith("§ ") else ""
            body = lines[1:] if head else lines
            parsed.append((head, body))
            units = self.by_chunk.get(c.chunk_id)
            if not units:  # 묶음 벡터가 없는 조각(사양 행 등)은 통째로 한 묶음, 점수는 순위로만
                cand.append((-1.0 - n, n, 0, len(body)))
                continue
            sims = (self.vecs[[u[0] for u in units]] @ q.T).max(axis=1)
            cand += [(float(s), n, u[1], u[2]) for s, u in zip(sims, units, strict=True)]
        keep: dict[int, set[int]] = {}
        used = 0
        for _, n, s, e in sorted(cand, key=lambda t: -t[0]):
            body = parsed[n][1]
            new = [i for i in range(s, min(e, len(body))) if i not in keep.get(n, set())]
            cost = sum(len(body[i]) + 1 for i in new) + (
                len(parsed[n][0]) + 1 if n not in keep else 0
            )
            if not new or used + cost > max_chars:
                continue
            keep.setdefault(n, set()).update(new)
            used += cost
        out: list[Chunk] = []
        for n, c in enumerate(chunks):
            if n not in keep:
                continue
            head, body = parsed[n]
            parts, prev = ([head] if head else []), -1
            for i in sorted(keep[n]):
                if prev >= 0 and i != prev + 1 or prev < 0 and i > 0:
                    parts.append(GAP)
                parts.append(body[i])
                prev = i
            if prev != len(body) - 1:
                parts.append(GAP)
            out.append(c.model_copy(update={"text": "\n".join(parts)}))
        return out
