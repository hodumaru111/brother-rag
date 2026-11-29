"""F3 Selective Verification — 일반적인 위험 신호가 있을 때만 기존 검증 단계(llm_steps.verify)를 한 번 더 쓴다.

- 전체 질문에 검증을 거는 방식(V7 의 verify)으로 되돌리지 않는다: 신호가 없으면(단순 조회 등) 호출 0 — #144 경로 그대로.
- 신호는 질문 구조(복합·확인형)와 F2 의 구조 점검 결과에서만 나온다. 평가셋 정답·문항 ID 를 보지 않는다.
- 검증 호출은 근거 공백을 메우지 않도록 프롬프트(verify_c1)가 제한하고, 코드 쪽에서도 검증 답에 초안·근거 어디에도 없는 숫자가
  새로 나오면 그 검증 답을 버리고 초안을 쓴다(ungrounded_numbers). 인용 형식이 어긋나면 기존 generate_answer 가 초안으로 되돌린다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from brag.completeness.relation import Finding
from brag.completeness.spec import QuestionSpec
from brag.schemas import Chunk

_NOT_FOUND = re.compile(r"확인되지\s*않|확인할\s*수\s*없|찾을\s*수\s*없|근거가\s*없")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CITE = re.compile(r"\[\s*\d+(?:\s*[,，]\s*\d+)*\s*\]")

# 단순 질문도 이 신호는 근거 관계의 위험이므로 검증 대상이 된다(모델 혼입 의심·조건 누락)
STRONG = ("sentence_model_mismatch", "condition_unlinked")
# 복합·확인형 질문일 때 검증 대상이 되는 구조 신호
STRUCTURAL = (
    "model_not_in_answer",
    "premise_unaddressed",
    "footnote_unlinked",
    "sentence_model_mismatch",
    "condition_unlinked",
)
# 이 신호가 있어야 검증을 부른다(질문 구조 신호 compound_requirements·premise_check 는 위험을 키우는 배경일 뿐 단독 트리거가 아니다.
# compound_always=true 로 켜면 복합 질문 전체를 검증한다 — 기본 꺼짐)
TRIGGERS = (*STRUCTURAL, "partial_not_found")
ALL_SIGNALS = (
    "compound_requirements",
    "premise_check",
    "partial_not_found",
    *STRUCTURAL,
)


def risk_signals(
    spec: QuestionSpec,
    findings: Sequence[Finding],
    draft: str,
    enabled: Sequence[str] = ALL_SIGNALS,
) -> list[str]:
    codes = {f.code for f in findings}
    sig: list[str] = []
    if spec.needs_checklist:
        if spec.compound:
            sig.append("compound_requirements")
        if spec.confirmation:
            sig.append("premise_check")
        if _NOT_FOUND.search(_CITE.sub("", draft)):
            sig.append("partial_not_found")
        sig += [c for c in STRUCTURAL if c in codes]
    else:  # 단순 질문: 근거 관계 위험(강한 신호)만
        sig += [c for c in STRONG if c in codes]
    return [s for s in dict.fromkeys(sig) if s in enabled]


def should_verify(signals: Sequence[str], compound_always: bool = False) -> bool:
    return any(s in TRIGGERS for s in signals) or (
        compound_always and "compound_requirements" in signals
    )


def _nums(s: str) -> set[str]:
    return {
        n.replace(",", "") for n in _NUM.findall(s) if len(n.replace(",", "").replace(".", "")) >= 2
    }


def ungrounded_numbers(verified: str, draft: str, chunks: Sequence[Chunk]) -> list[str]:
    """검증 답의 숫자(2자리 이상) 중 초안과 근거 어디에도 없는 것. 인용 번호([n])는 제외."""
    ctx = " ".join(c.text for c in chunks)
    known = _nums(_CITE.sub("", draft)) | _nums(ctx)
    return sorted(_nums(_CITE.sub("", verified)) - known)


def accept_verified(draft: str, verified: str, chunks: Sequence[Chunk]) -> bool:
    """검증 답을 받아들일지: 근거·초안에 없는 새 숫자가 있으면 거부(근거 공백을 지어서 메운 것으로 본다)."""
    return not ungrounded_numbers(verified, draft, chunks)
