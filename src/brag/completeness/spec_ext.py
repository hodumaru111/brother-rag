"""F1_EXT — F1(요구 항목 점검표)의 복합 질문 감지 범위 확장. 결정론, **LLM 호출 0**, 검색·근거 선택 불변.

기존 F1(`spec.py`)은 그대로 둔다. 이 모듈은 설정 `requirement_aware.extended: true` 일 때만 쓰인다(기본 꺼짐).
F1 이 놓치던 질문 구조를 **일반적인 한국어 문의 구조**(어휘 표지)로 더 감지한다 — 특정 문항·모델명·오류 코드·공식 질문 표현을 보지 않는다:
  다중 요청(문장 단위·열거) · 이미 한 조치와 남은 조치 · 전제 교정(수치 없는 것 포함) · 제외 조건(소거) ·
  작업 순서 · 조건·예외 결합 · 여러 문서 · 금지·주의 · 계산과 적용 조건.
점검표는 감지된 구조의 줄만 붙이고(최대 4줄 추가), 질문이 요구하지 않은 내용을 강제하거나 이미 한 조치를 해결책으로 반복하게 하지 않는다.
구조적 표지 감지일 뿐 의미 이해가 아니다 — 오탐·미탐이 있다(평가: scripts/eval_f1_detection.py, 합성 질문).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, fields

from brag.completeness.spec import (
    QuestionSpec,
    analyze_question,
    checklist_header,
    render_checklist,
)

_MODEL = re.compile(r"(?:HL|DCP|MFC)-\w+")
_SENT = re.compile(r"[?？]|(?<=[.!。])\s+")
_ASK_SENT = re.compile(
    r"알려|설명|안내|정리|말씀|확인|보여|궁금|알고\s?싶|무엇|뭐|어떻|어떤|얼마|몇|언제|왜|어디|"
    r"나요|가요|까요|죠|습니까|입니까|있는지|인지|맞는지|맞나|있을까"
)
_ENUM = re.compile(r"[,，]|및|그리고|또한|와\s|과\s|하고\s|이랑\s|랑\s")
_DONE_A = re.compile(
    r"(?:이미|벌써|방금)[^.?!]{0,25}(?:했|해\s?봤|봤|시도|교체했|청소했|재시작|껐|끼웠|넣었|바꿨|확인했|초기화|보충했|연결했|뺐)"
)
_DONE_B = re.compile(
    r"(?:했는데|했지만|봤는데|봐도|해도|했는데도)[^.?!]{0,30}(?:안\s?(?:돼|되|나|됩)|여전|계속|그대로|똑같|나와|떠요|흐려|문제|실패)"
)
_PREMISE = re.compile(
    r"라던데|다던데|라고\s?(?:하던데|들었|알고|해서)|라는데|다고\s?(?:하던데|들었|알고|해서)|들었는데|알고\s?있는데|"
    r"로\s?알고|맞나요|맞습니까|맞는지|맞죠|사실인가요|사실입니까|사실이|아닌가요"
)
_ELIM = re.compile(
    r"아닌|아니라|않은|않는|못\s?하는|안\s?되는|안\s?하는|불가능한|수\s?없는|제외|이외|빼고|말고|외에"
)
_LIST_CTX = re.compile(r"중에서|중\s|가운데|모두|전부|전체|종류|크기|방식|형식|모델|기능|항목")
_ORDER = re.compile(
    r"순서|단계|차례|그\s?다음|한\s?뒤|한\s?다음|하고\s?나서|난\s?뒤|끝낸\s?뒤|마친\s?뒤|기\s?전에|후에|이후에"
)
_PROC = re.compile(
    r"설정|교체|설치|청소|연결|등록|초기화|갱신|보충|해제|열기|제거|출력|저장|만들|입력|변경|복구|방법|절차|과정|준비|확인"
)
_COND = re.compile(
    r"으면|이면|라면|려면|하면|되면|다면|[했할일]을\s?때|할\s?때|일\s?때|때와|때는|경우|하면서|동시에|"
    r"조건|제한|예외|단,|다만|이상|이하|미만|초과|에\s?한해|에서만|만\s?가능"
)
_COND_WORD = re.compile(r"조건|제한|예외")
_DOCS = re.compile(r"설명서|브로슈어|카탈로그|가이드|QSG|사양서|FAQ|매뉴얼|안내서")
_CAUTION = re.compile(
    r"주의|금지|하면\s?안|해서는\s?안|써도\s?되|해도\s?되|사용해도|넣어도|손상|고장|위험|하지\s?마|쓰면\s?안"
)
_CALC_WORD = re.compile(r"계산|며칠|걸리는\s?시간|나누|곱|환산|평균|합계|총\s?몇|몇\s?번")
_QTY = re.compile(r"\d[\d,]*\s?(?:매|장|분|초|개|병|시간)")
_QTY_ASK = re.compile(r"몇|얼마|며칠|걸리")

# 점검표에 붙일 구조의 우선순위(추가 줄은 최대 MAX_EXT_LINES 개)
PRIORITY = (
    "premise_any",
    "done_actions",
    "elimination",
    "ordered_procedure",
    "condition_combo",
    "calc",
    "cross_doc",
    "caution",
    "multi_request",
)
MAX_EXT_LINES = 4


@dataclass(frozen=True)
class QuestionSpecExt(QuestionSpec):
    multi_request: bool = False
    done_actions: bool = False
    premise_any: bool = False
    elimination: bool = False
    ordered_procedure: bool = False
    condition_combo: bool = False
    cross_doc: bool = False
    caution: bool = False
    calc: bool = False

    @property
    def ext_flags(self) -> tuple[str, ...]:
        return tuple(k for k in PRIORITY if getattr(self, k))

    @property
    def needs_checklist(self) -> bool:  # type: ignore[override]
        return QuestionSpec.needs_checklist.fget(self) or bool(self.ext_flags)  # type: ignore[attr-defined]


def _flags(question: str, base: QuestionSpec) -> dict[str, bool]:
    q = _MODEL.sub(" ", question)
    segs = [s for s in _SENT.split(q) if s and s.strip()]
    ask_segs = sum(1 for s in segs if _ASK_SENT.search(s))
    n_enum = len(_ENUM.findall(q))
    multi_request = (
        ask_segs >= 2 or n_enum >= 2 or (n_enum >= 1 and bool(re.search(r"그리고|또한|및", q)))
    )
    conds = set(_COND.findall(q))
    return {
        "multi_request": multi_request,
        "done_actions": bool(_DONE_A.search(q) or _DONE_B.search(q)),
        "premise_any": bool(_PREMISE.search(q)),
        "elimination": bool(_ELIM.search(q) and _LIST_CTX.search(q)),
        "ordered_procedure": bool(_ORDER.search(q) and _PROC.search(q)),
        "condition_combo": len(conds) >= 2 or (len(conds) >= 1 and bool(_COND_WORD.search(q))),
        "cross_doc": len(set(_DOCS.findall(q))) >= 2,
        "caution": bool(_CAUTION.search(q)) and (multi_request or ask_segs >= 2),
        "calc": bool(_CALC_WORD.search(q) or (_QTY.search(q) and _QTY_ASK.search(q))),
    }


def analyze_question_ext(
    question: str, models: list[str], reqs: list | None = None
) -> QuestionSpecExt:
    """기존 F1 분석(모델·항목·비교·제시값 확인)에 확장 표지를 더한다. 기존 필드는 F1 과 같다."""
    base = analyze_question(question, models, reqs)
    return QuestionSpecExt(
        **{f.name: getattr(base, f.name) for f in fields(QuestionSpec)}, **_flags(question, base)
    )


_LINES = {
    "premise_any": "- 질문의 전제(…라던데·맞나요)가 근거와 맞는지 먼저 확인하고 다르면 근거의 사실로 바로잡으세요. 전제를 사실로 단정하지 마세요.",
    "done_actions": "- 질문에서 이미 해 본 조치는 해결책으로 반복하지 말고, 아직 하지 않은 조치만 근거에서 찾아 안내하세요.",
    "elimination": "- 질문의 제외 조건을 하나씩 적용해 걸러낸 결과를 쓰고, 걸러진 항목은 이유와 함께 쓰세요.",
    "ordered_procedure": "- 근거에 있는 단계를 순서대로 건너뛰지 말고 쓰세요. 순서를 바꾸지 말고 메뉴·버튼 이름은 근거 표기 그대로 쓰세요.",
    "condition_combo": "- 질문의 조건을 모두 만족하는 경우만 답하고, 조건·예외·제한은 해당 값·방법과 함께 쓰세요.",
    "calc": "- 계산이 필요하면 근거에 적힌 값과 단위·조건을 먼저 쓰고, 근거에 없는 수치는 만들지 마세요.",
    "cross_doc": "- 문서별로 근거를 나눠 쓰고, 문서마다 값이 다르면 둘 다 밝히세요.",
    "caution": "- 근거에 금지·주의사항이 있으면 해당 작업과 함께 쓰세요(근거에 없으면 만들지 마세요).",
    "multi_request": "- 질문이 묻는 항목을 하나씩 모두 답하세요(묻지 않은 항목은 덧붙이지 마세요).",
}


def render_checklist_ext(spec: QuestionSpecExt, *, safe: bool = False) -> str:
    """F1 점검표(감지된 기존 구조 줄) + 확장 구조 줄(우선순위 상위 MAX_EXT_LINES 개). 단순 질문이면 빈 문자열."""
    if not spec.needs_checklist:
        return ""
    base = render_checklist(spec, safe=safe)  # 기존 F1 이 감지한 구조가 없으면 빈 문자열
    ext = [k for k in spec.ext_flags if not (k == "multi_request" and spec.multi_item)]
    # 기존 F1 이 이미 같은 요구를 점검표에 넣은 경우(전제 수치 확인)는 중복하지 않는다
    if spec.confirmation:
        ext = [k for k in ext if k != "premise_any"]
    lines = [_LINES[k] for k in ext[:MAX_EXT_LINES]]
    if base:
        return base + ("\n" + "\n".join(lines) if lines else "")
    header = checklist_header(safe)  # 기존 F1 과 같은 머리말 재사용
    return header + "\n" + "\n".join(lines)
