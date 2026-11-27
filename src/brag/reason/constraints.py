"""예외·금지·제한 조건 강조 힌트 (LLM 호출 0, 기본 꺼짐: optimization.constraint_hint.enabled).

문제: 같은 항목에 '일반 사양'(예: 용량 80매)과 '예외·금지·제한 조건'(예: Letter/A4 이상은 한 번에 1매만, 본드지 사용 금지)이 함께 있을 때
생성 모델이 일반 값만 답하고 예외를 빠뜨리거나 반대로 답하는 오류가 난다(B 의 DEV30 반대 답변 분석: 입력에 조건이 있었는데도 일반 값으로 답함).

방법: 최종 컨텍스트 청크 본문에서 예외·금지·제한 표지(사용하지 마십시오·금지·제외·~만·한 번에 N매·이상의/이하의·단/다만 등)가 있는 문장 중
질문 핵심어와 충분히 겹치는 것만 골라 '일반 값보다 우선하는 조건' 목록으로 생성 질문 뒤에 덧붙인다. 새 사실을 만들지 않고 근거 본문 문장을 그대로(길이만 제한) 보여 준다.
문장 선택은 어휘 표지 기반이라 의미 판정이 아니다 — 근거 충분성 판단이나 삭제에는 쓰지 않으며, 표지가 없거나 겹침이 낮으면 아무것도 덧붙이지 않는다(기존 동작).
모델별 귀속은 문장이 속한 청크의 적용 모델이 질문 모델과 겹칠 때만 쓴다. qid·정답 문구는 보지 않는다.
"""

from __future__ import annotations

import re

from brag.reason.select import qrel, question_terms
from brag.schemas import Chunk

CUES = re.compile(
    r"사용하지\s*마십시오|하지\s*마십시오|사용할\s*수\s*없|금지|제외|불가|"
    r"[가-힣A-Za-z0-9]+\s*만\s*(?:넣|사용|지원|가능|인쇄|저장)|\d+\s*(?:매|장|개)\s*만|한\s*번에\s*\d+\s*(?:매|장|개)|"
    r"이상의\s*용지|이하의\s*용지|이외|단\s*,|다만|경우에만|반드시"
)
_SPLIT = re.compile(r"(?<=[.!?。])\s+|[\n•·]+|\s{2,}")


def constraint_block(
    question: str,
    chunks: list[Chunk],
    models: list[str],
    max_items: int = 4,
    max_chars: int = 140,
    min_rel: float = 0.15,
) -> tuple[str, list[dict]]:
    terms = question_terms(question)
    seen: set[str] = set()
    found: list[tuple[float, str, str]] = []
    for c in chunks:
        if models and not set(models) & set(c.applicable_models):
            continue
        for sent in _SPLIT.split(c.text):
            sent = re.sub(r"\s+", " ", sent).strip()
            if not 8 <= len(sent) <= 400 or not CUES.search(sent):
                continue
            key = re.sub(r"\s+", "", sent)
            if key in seen:
                continue
            body = re.sub(r"\s+", "", sent).lower()
            rel = qrel(sent + " " + c.title, terms)
            # 문장이 질문의 변별력 있는 핵심어(3자 이상)를 하나 이상 직접 담고 질문과 어느 정도 겹칠 때만(범용 경고문 제외)
            if rel >= min_rel and any(len(t) >= 3 and t in body for t in terms):
                seen.add(key)
                found.append((rel, sent, c.chunk_id))
    found.sort(key=lambda x: -x[0])
    top = found[:max_items]
    if not top:
        return "", []
    lines = [
        "",
        "",
        "[예외·제한 조건] 근거 본문에서 찾은 예외·금지·제한 문장입니다. 일반 사양 값과 함께 있으면 이 조건을 빠뜨리지 말고, 해당하는 용지·모델·상황에 적용되는 값으로 답하세요(일반 값만 답하지 마세요).",
    ]
    lines += [f"- {s[:max_chars]}" for _, s, _ in top]
    return "\n".join(lines), [{"chunk_id": cid, "sentence": s[:max_chars]} for _, s, cid in top]
