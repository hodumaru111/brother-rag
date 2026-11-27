"""복합 조건 근거 매트릭스 (진단용 보조 신호). 최종 답을 강제하지 않는다.

필요 칸 = 모델 × 사양 항목(×모드). 각 칸의 상태:
  SUPPORTED     실제 근거(브로슈어 사실)가 확보되어 조건을 만족함이 확인됨
  CONTRADICTED  실제 근거로 조건을 만족하지 않음이 확인됨
  UNKNOWN       근거가 없거나 미기재 — 미기재를 CONTRADICTED 로 바꾸지 않는다
  CONFLICT      같은 조건에서 출처 값이 서로 다름 (한쪽을 고르지 않는다)

combine(): AND/OR/NOT 규칙
  AND  하나라도 CONTRADICTED → CONTRADICTED / 전부 SUPPORTED → SUPPORTED / 그 외 UNKNOWN(CONFLICT 포함 시 CONFLICT)
  OR   하나라도 SUPPORTED → SUPPORTED / 전부 CONTRADICTED → CONTRADICTED / 그 외 UNKNOWN
  NOT  SUPPORTED ↔ CONTRADICTED, UNKNOWN·CONFLICT 는 그대로

coverage(): 질문이 요구하는 칸 중 상위 K 근거에 사실이 들어온 칸의 비율. 근거 '충분성'의 하한 신호이며,
정답 페이지 hit 과 다르다(페이지를 찾아도 모델별 필요 칸이 없으면 부족).
"""

from __future__ import annotations

from enum import StrEnum


class S(StrEnum):
    SUPPORTED = "SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    UNKNOWN = "UNKNOWN"
    CONFLICT = "CONFLICT"


def combine(op: str, states: list[S]) -> S:
    if not states:
        return S.UNKNOWN
    if op == "AND":
        if S.CONTRADICTED in states:
            return S.CONTRADICTED
        if all(s == S.SUPPORTED for s in states):
            return S.SUPPORTED
        return S.CONFLICT if S.CONFLICT in states else S.UNKNOWN
    if op == "OR":
        if S.SUPPORTED in states:
            return S.SUPPORTED
        if all(s == S.CONTRADICTED for s in states):
            return S.CONTRADICTED
        return S.CONFLICT if S.CONFLICT in states else S.UNKNOWN
    if op == "NOT":
        if len(states) != 1:
            raise ValueError("NOT 은 하나의 상태만 받는다")
        s = states[0]
        return {S.SUPPORTED: S.CONTRADICTED, S.CONTRADICTED: S.SUPPORTED}.get(s, s)
    raise ValueError(f"알 수 없는 연산: {op}")


def extreme(values: dict[str, float | None], kind: str) -> tuple[list[str], bool]:
    """최대/최소 비교. 값이 하나라도 확인되지 않으면 전체 최댓값·최솟값을 확정하지 않는다(complete=False).
    동률은 모두 돌려준다. 반환: (후보 모델들, 전체 확정 여부)."""
    known = {m: v for m, v in values.items() if v is not None}
    if not known:
        return [], False
    best = max(known.values()) if kind == "max" else min(known.values())
    return [m for m, v in known.items() if v == best], len(known) == len(values)


def coverage(
    cells: dict[tuple[str, str], list[str]], top_chunk_ids: list[str]
) -> tuple[int, int, list[tuple[str, str]]]:
    """cells: {(모델, 항목): [그 칸을 담은 청크 ID들]} → (확보 칸 수, 필요 칸 수, 빠진 칸)."""
    top = set(top_chunk_ids)
    missing = [k for k, ids in cells.items() if not top & set(ids)]
    return len(cells) - len(missing), len(cells), missing
