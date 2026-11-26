"""로컬 재정렬(#122 local_rerank) 실행 상태 분류 — 실험 산출물 전용(공식 schemas·metrics 불변).

파이프라인(src/brag/pipeline.py)은 `local_reranker 가 있고 후보 수 > top_k_final 이고 시간이 남았을 때만` 재정렬하고
trace 에 local_rerank_ok 를 남긴다: True=성공, False=예외로 검색 순위 그대로 진행(fallback), 키 없음(None)=실행 안 함.
None 은 성공도 실패도 아니므로 후보 수로 사유를 가른다.

상태
- ok            : 실제 재정렬 성공
- failed        : 실제 실패(예외 → 검색 순위 fallback). 재정렬 결과로 기록하면 안 됨
- skipped_le_k  : 정상 생략 — 모델 필터 뒤 후보가 K 이하(#122 설계). 검색 순위가 그대로 최종 순위
- skipped_empty : 후보 0개(근거 없음·빈 후보)
- unmeasured    : 후보가 K 초과인데 실행 기록이 없음(시간 초과 등) 또는 trace 에 후보 정보가 없음
- disabled      : 이 변형은 재정렬을 쓰지 않음
"""

from __future__ import annotations

OK, FAILED, SKIP_LE_K, SKIP_EMPTY, UNMEASURED, DISABLED = (
    "ok",
    "failed",
    "skipped_le_k",
    "skipped_empty",
    "unmeasured",
    "disabled",
)
NORMAL = {OK, SKIP_LE_K, SKIP_EMPTY, DISABLED}  # 평가를 계속해도 되는 상태


def classify(trace: dict | None, enabled: bool, k_final: int) -> tuple[str, str | None]:
    """(상태, 사유). trace 는 RagPipeline.answer 가 채운 dict."""
    if not enabled:
        return DISABLED, None
    tr = trace or {}
    ok = tr.get("local_rerank_ok")
    if ok is True:
        return OK, None
    if ok is False:
        return FAILED, "reranker_exception_fallback_to_search_order"
    k_final = int(
        tr.get("k_final", k_final)
    )  # adaptive_k 가 켜져 있으면 파이프라인이 문항별 K 를 trace 에 남긴다
    cands = tr.get("candidates")
    if cands is None:
        return UNMEASURED, "trace_missing_candidates"
    n = len(cands)
    if n == 0:
        return SKIP_EMPTY, "no_candidates"
    if n <= k_final:
        return SKIP_LE_K, f"candidates={n}<=k={k_final}"
    return UNMEASURED, f"candidates={n}>k={k_final}_but_not_run(deadline_or_unknown)"
