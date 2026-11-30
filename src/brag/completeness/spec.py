"""질문 → 답변 요구 항목 분석 + 답변 점검표 (F1 Requirement-aware Generation 의 재료). LLM 호출 0, 결정론.

입력은 질문 문자열·질문에서 찾은 모델 코드·(있으면) 기존 하위 검색어와 기존 요구사항(selector.requirements) 뿐이다.
평가셋의 정답 정보·문항 ID 는 이 모듈에 들어올 길이 없다(시그니처에 없음).

기존 장치와의 차이
- 프롬프트 v16 의 규칙(고정 7줄)·v16_cx(고정 5줄 지침을 모든 질문에 붙임)와 달리, 점검표는 **질문이 복합일 때만** 질문 뒤에
  그 질문의 모델·항목·비교·제시값을 열거해 붙인다. 단순 조회(모델 1개·항목 1개)에는 아무것도 붙이지 않아 기존 프롬프트가 그대로다.
- subq 힌트(render_subq)는 LLM 이 만든 하위 검색어 문장을 그대로 나열할 뿐이지만, 점검표는 모델 × 항목 격자·비교 결론 순서·
  질문이 제시한 값의 일치/불일치 확인처럼 '무엇을 빠뜨리지 말아야 하는지'의 종류를 구분해 요구한다.
- keep_partial_answer·context_order 와 묶이지 않는다(독립 플래그).
이 점검표는 근거 충분성이나 의미 검증의 주장이 아니다 — 생성 모델에게 요구 항목을 상기시키는 입력일 뿐이다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from brag.reason.match import asked_dims
from brag.reason.units import NUM_UNIT

_COMPARE = re.compile(
    r"가장|제일|차이|비교|어느\s*(?:쪽|모델)|(?:중|중에서)\s*\S*\s*(?:무거|가벼|큰|작|빠르|느리|많|적)"
)
_ENUM = re.compile(r"각각|모두|전부|둘\s*다")
_CONFIRM = re.compile(
    r"맞(?:나요|습니까|아요|는지|죠)|사실(?:인가요|입니까)|라(?:던데|는데|고\s*(?:하|들|알))|던데"
)
_NEG_SET = re.compile(r"없는|아닌|않는|못하는|제외|불가능한")
_BASIS = re.compile(r"기준|측정|조건|규격")

DIM_LABEL = {
    "capacity": "용량·매수",
    "extent": "폭·길이·높이",
    "speed": "속도·시간",
    "resolution": "해상도",
    "weight": "무게",
    "noise": "소음",
    "power": "전력",
    "count": "개수",
    "life": "수명·출력 가능 매수",
    "size": "크기",
}


@dataclass(frozen=True)
class QuestionSpec:
    models: tuple[str, ...] = ()
    items: tuple[str, ...] = ()  # 묻는 항목 이름(엔진 요구사항 항목 또는 질문 차원 라벨)
    premise: tuple[str, ...] = ()  # 질문이 제시한 값(숫자+단위) — 확인형 질문일 때만
    multi_model: bool = False
    multi_item: bool = False
    comparison: bool = False
    confirmation: bool = False
    negative_set: bool = False
    basis: bool = False
    cells: int = 0  # 모델 × 항목 칸 수(기존 요구사항 수, 없으면 모델 수 × 항목 수)

    @property
    def needs_checklist(self) -> bool:
        return (
            self.multi_model
            or self.multi_item
            or self.comparison
            or self.confirmation
            or self.negative_set
        )

    @property
    def compound(self) -> bool:
        """여러 요구가 겹친 질문: 모델이 여럿이면서 항목·비교·부정 집합이 겹치거나, 확인할 칸이 3개 이상."""
        return (
            self.multi_model and (self.multi_item or self.comparison or self.negative_set)
        ) or self.cells >= 3


def _norm_values(question: str) -> tuple[str, ...]:
    out: list[str] = []
    for m in NUM_UNIT.finditer(question):
        v = f"{m.group(1).replace(',', '')}{m.group(2)}"
        if v not in out:
            out.append(v)
    return tuple(out)


def analyze_question(
    question: str,
    models: list[str],
    reqs: list | None = None,
) -> QuestionSpec:
    """reqs 는 brag.reason.select.Requirement 목록(모델·항목명)이거나 None.

    기존 하위 검색어(rewrite)는 복합 여부의 근거로 쓰지 않는다: 저장된 #144 기록에서 단순 조회 질문에도 항상 2개 이상 생성되어
    (56/56 문항) 구분력이 없다. 질문 문자열의 구조(모델 수·묻는 차원·열거어·비교어·제시값)와 기존 엔진 요구사항만 쓴다.
    """
    ms = tuple(dict.fromkeys(models))
    clauses = tuple(dict.fromkeys(r.clause for r in (reqs or [])))
    dims = asked_dims(question)
    items = clauses or tuple(DIM_LABEL[d] for d in sorted(dims) if d in DIM_LABEL)
    n_items = max(len(clauses), len(dims))
    premise = _norm_values(question) if _CONFIRM.search(question) else ()
    cells = len(reqs) if reqs else len(ms) * len(items)
    return QuestionSpec(
        models=ms,
        items=items,
        premise=premise,
        multi_model=len(ms) >= 2,
        multi_item=n_items >= 2 or bool(_ENUM.search(question)),
        comparison=bool(_COMPARE.search(question)),
        confirmation=bool(premise),
        negative_set=bool(_NEG_SET.search(question)) and len(ms) >= 2,
        basis=bool(_BASIS.search(question)),
        cells=cells,
    )


HEADER = (
    "[답변 점검표] 아래를 빠짐없이 답에 반영하세요. 근거에 적힌 값은 단위·측정 조건·각주와 함께 쓰고, "
    '근거에 없는 항목만 "설명서에서 확인되지 않습니다"로 구분하세요. 근거에 없는 값은 만들지 마세요.'
)
# F1_SAFE 머리말(requirement_aware.safe, 기본 꺼짐): 근거 계약(프롬프트 규칙 3)이 점검표보다 우선함을 먼저 밝힌다.
# 기존 머리말은 규칙 3 의 '일부만 근거가 있을 때' 가지만 되풀이하고 '핵심 요구 전부에 근거가 없으면 INSUFFICIENT_EVIDENCE 한 줄' 가지를 빠뜨린 채
# '빠짐없이 답에 반영'을 요구해, 근거가 전혀 없는 복합 질문에서도 항목별 답변(+관련 설명)으로 기울게 한다(독립 평가에서 정상 거부 7/8 → 1/8).
HEADER_SAFE = (
    "[답변 점검표] 근거 계약(규칙 3)이 이 점검표보다 우선합니다. 질문의 핵심 요구 전부에 근거가 없으면 점검표를 쓰지 말고 "
    '"INSUFFICIENT_EVIDENCE" 한 줄만 출력하고 관련 일반 정보를 덧붙이지 마세요. 일부만 근거가 있으면 근거가 있는 항목만 '
    '아래대로(값은 단위·측정 조건·각주와 함께) 답하고 나머지는 "설명서에서 확인되지 않습니다"로만 표시하세요. '
    "질문의 전제가 근거와 다르면 근거의 사실로 바로잡으세요. 근거에 없는 값은 만들지 마세요."
)


def checklist_header(safe: bool = False) -> str:
    return HEADER_SAFE if safe else HEADER


def render_checklist(spec: QuestionSpec, *, safe: bool = False) -> str:
    """질문 뒤에 붙일 답변 점검표. 단순 조회(점검표 불필요)면 빈 문자열 — 프롬프트가 기존과 같다. safe=True 면 근거 우선 머리말."""
    if not spec.needs_checklist:
        return ""
    lines = [checklist_header(safe)]
    if spec.multi_model:
        lines.append(
            f"- 모델별로 따로 확인: {', '.join(spec.models)} "
            "(모든 모델을 답에 쓰고, 한 모델의 값을 다른 모델의 값으로 옮기지 마세요)"
        )
    if spec.items:
        grid = " (모델 × 항목마다 하나씩)" if spec.multi_model and len(spec.items) >= 2 else ""
        lines.append(f"- 묻는 항목: {' / '.join(spec.items)}{grid}")
    if spec.comparison:
        lines.append("- 비교: 비교 대상 각 모델의 값을 모두 먼저 쓴 뒤 결론을 쓰세요.")
    if spec.negative_set:
        lines.append(
            "- 해당하는 모델과 해당하지 않는 모델을 나누어 쓰고, 판정의 근거가 된 각 모델의 기능·값을 함께 쓰세요."
        )
    if spec.confirmation:
        lines.append(
            f"- 질문이 제시한 값({', '.join(spec.premise)})을 근거의 값과 하나씩 대조해 일치·불일치를 밝히고, "
            "불일치하면 근거의 올바른 값과 '제시된 값은 해당 모델의 값이 아님'을 함께 쓰세요."
        )
    return "\n".join(lines)
