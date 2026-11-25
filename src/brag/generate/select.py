"""생성 근거의 줄 단위 추출 선택 (optimization.context_select, 역할 C).

토큰 효율 가감점(#106) 대응. 쪽 전체 대신 질문과 관련된 줄만 생성에 넣는다.
- 쪽을 줄(문장·표 행) 단위로 나누고, 질문·하위 검색어와의 BM25 점수로 줄을 고른다 (RECOMP 추출형과 같은 방식,
  학습한 모델 없이 검색 단계의 Kiwi 토큰화를 그대로 쓴다).
- 쪽 머리(제목·절 이름) head_lines 줄은 항상 넣고, 점수가 높은 top_lines 줄을 넣은 뒤 그 주변을 최대 max_expand 줄까지
  1줄씩 넓혀 글자 예산을 채운다 (표는 칸 하나가 한 줄이라 주변을 넓혀야 모델명·값이 이어진다).
- 고른 줄은 원래 순서대로 잇고, 빠진 구간은 "…" 로 표시한다. 맞는 줄이 없으면 앞부분을 예산만큼 넣는다.
질문 내용으로 분기하지 않는다 (점수는 토큰 겹침으로만 계산).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from rank_bm25 import BM25Okapi

Tokenize = Callable[[str], list[str]]
GAP = "…"
_WORD = re.compile(r"[0-9A-Za-z가-힣][0-9A-Za-z가-힣.]*")


def simple_tokenize(text: str) -> list[str]:
    """Kiwi 를 찾지 못했을 때의 대체 토큰화 (공백·기호 기준)."""
    return [w.lower() for w in _WORD.findall(text)]


def select_lines(
    text: str,
    queries: Sequence[str],
    tokenize: Tokenize,
    *,
    max_chars: int,
    window: int = 1,
    head_lines: int = 2,
    top_lines: int = 4,
    max_expand: int = 8,
    drop_terms: Sequence[str] = (),
) -> str:
    """text 에서 queries 와 관련된 줄을 max_chars 안에서 골라 원래 순서로 잇는다."""
    if max_chars < 1:
        raise ValueError("max_chars 는 1 이상이어야 합니다")
    if len(text) <= max_chars:
        return text
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    if not lines:
        return text[:max_chars]

    drop = {t.lower() for t in drop_terms}
    q_tokens = [t for q in queries for t in tokenize(q) if t not in drop]
    scores = (
        BM25Okapi([tokenize(ln) or ["_"] for ln in lines]).get_scores(q_tokens)
        if q_tokens
        else [0.0] * len(lines)
    )

    keep: set[int] = set()
    used = 0

    def add(i: int) -> bool:
        nonlocal used
        if i in keep or not 0 <= i < len(lines):
            return True
        cost = len(lines[i]) + 1
        if used + cost > max_chars:
            return False
        keep.add(i)
        used += cost
        return True

    for i in range(min(head_lines, len(lines))):
        add(i)
    # 점수 높은 줄(top_lines 개)을 먼저 넣고, 그 주변을 1줄씩 넓혀 가며 예산을 채운다.
    # 표는 추출하면 칸 하나가 한 줄이라(예: 모델명 줄과 값 줄이 떨어짐) 주변을 넓혀야 행이 이어진다
    ranked = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])[
        :top_lines
    ]
    full = False
    for i in ranked:
        if not add(i):
            full = True
            break
    for d in range(1, max(window, 1) + len(lines)):
        if full:
            break
        grew = False
        for i in ranked:
            for j in (i - d, i + d):
                if 0 <= j < len(lines) and j not in keep:
                    if not add(j):
                        full = True
                        break
                    grew = True
            if full:
                break
        if not grew or d >= max_expand:
            break
    if len(keep) <= min(head_lines, len(lines)):  # 맞는 줄 없음 -> 앞부분
        out, n = [], 0
        for ln in lines:
            if n + len(ln) + 1 > max_chars:
                break
            out.append(ln)
            n += len(ln) + 1
        return "\n".join(out) or lines[0][:max_chars]

    out: list[str] = []
    prev = -1
    for i in sorted(keep):
        if prev >= 0 and i != prev + 1:
            out.append(GAP)
        out.append(lines[i])
        prev = i
    if prev != len(lines) - 1:
        out.append(GAP)
    return "\n".join(out)
