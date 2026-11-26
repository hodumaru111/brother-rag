"""질문 유형·출력 형식 규칙 (LLM 호출 없음, 질문 문장만 사용). 평가셋 정답·Gold·qid 를 입력으로 받지 않는다."""

from __future__ import annotations

import re

from .text import MODEL

HOWTO = re.compile(
    r"(어떻게|방법|하려면|설정하려|변경하려|절차|순서|단계|교체|청소|설치|해제|취소|출력하려|인쇄하려|등록|초기화|재설정|연결하려|눌러야|해야 하|어디에서|무엇을 해야|무엇을 해야)"
)
TROUBLE = re.compile(
    r"(오류|문제|안 ?(되|나옵|보|켜|인쇄)|해결|메시지|점등|깜박|불량|끊기|걸리|막히)"
)
SPEC = re.compile(
    r"(얼마|몇|최대|최소|최고|무게|소비 전력|해상도|크기|속도|용량|지원하|가능한|범위|온도|습도|소음|규격|길이|너비|깊이|비트|매)"
)
COND = re.compile(r"(조건|경우|때|제한|예외|단,|다만|이상|이하|초과|미만|각주|측정)")
COMPARE = re.compile(r"(각각|비교|차이|어느 모델|둘 중|중 .*(은|는) ?무엇)")
HIER = re.compile(r"(어느 (장|절|메뉴)|메뉴 경로|경로|목차|하위 (메뉴|항목))")
NOEVID = re.compile(
    r"(가격|재고|판매량|판매|운영 시간|A/S|보증|전기 요금|지난|오늘|현재 IP|출장비|고장 발생|누적)"
)


def question_models(q: str) -> list[str]:
    return list(dict.fromkeys(MODEL.findall(q)))


def classify(q: str) -> dict:
    models = question_models(q)
    howto = bool(HOWTO.search(q))
    trouble = bool(TROUBLE.search(q))
    spec = bool(SPEC.search(q))
    cond = bool(COND.search(q))
    compare = len(models) >= 2 or bool(COMPARE.search(q))
    if howto and not (spec and not trouble and compare):
        t = "troubleshoot" if trouble and not re.search(r"(방법|어떻게)", q) else "howto"
    elif compare and cond:
        t = "complex"
    elif compare:
        t = "compare"
    elif spec and cond:
        t = "complex"
    elif spec:
        t = "spec"
    elif trouble:
        t = "troubleshoot"
    else:
        t = "general"
    flags = {
        "table_footnote": spec and bool(re.search(r"(각주|참고|조건|측정|기준|이상|이하)", q)),
        "hierarchy": bool(HIER.search(q)),
        "no_evidence_likely": bool(NOEVID.search(q)),
    }
    return {"type": t, "models": models, "n_models": len(models), **flags}


FORMATS = [
    ("table", re.compile(r"(표로|표 형식|표 형태|테이블)")),
    ("json", re.compile(r"(JSON|json)")),
    ("one_line", re.compile(r"(한 줄|한줄|한 문장)")),
    (
        "numbered",
        re.compile(r"(번호를 붙|번호 목록|단계별로|순서대로 (나열|정리)|목록으로|리스트로)"),
    ),
]


def output_formats(q: str) -> list[str]:
    """질문에 명시된 형식 요구만 추출."""
    return [n for n, p in FORMATS if p.search(q)]
