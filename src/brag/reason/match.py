"""질문 의도 ↔ 사실 항목 의미 일치 검증기 (LLM 호출 0). 결정론 추론·D2 관계 주입·Coverage-aware Selection·Dynamic Top-K 가 함께 쓴다.

왜 필요한가: 같은 기능 이름(ADF)이 들어 있다는 이유만으로 '매수' 사실이 '원고 폭·길이'나 '광학 해상도' 질문에 붙으면 틀린 판단 근거가 된다.
그래서 질문이 묻는 **속성 차원**(매수·폭/길이·속도·해상도·무게·소음·전력·개수·수명·크기)과 사실 항목의 차원을 따로 구하고,
차원이 겹칠 때만 같은 항목으로 본다. 키워드 일치만으로 적용·충분성을 판정하지 않는다.

- asked_dims(question): 질문이 묻는 차원 집합(없으면 기능 지원 여부 같은 일반 질문)
- fact_dims(attr, units, value): 사실 항목의 차원 집합(항목명·단위·값에서 구함, 기능·목록형은 {"feature"})
- compatible(asked, fact): 묻는 차원이 없으면 True, 있으면 교집합이 있어야 True
- procedural_reason(question): 절차·설치·설정·문제 해결 등 사양 판단 범위 밖이면 사유, 아니면 None → 호출자는 기존 RAG 로 fallback
모든 판단은 질문·사실 항목 문자열만 본다(qid·Gold·정답 문구 없음).
"""

from __future__ import annotations

import re

Q_DIMS: dict[str, re.Pattern] = {
    "capacity": re.compile(r"매수|몇\s*(?:장|매)|용량|수용|\d+\s*매"),
    "extent": re.compile(r"폭|길이|너비|높이|가로|세로"),
    "speed": re.compile(r"속도|\bipm\b|\bppm\b|\bcpm\b|분당|몇\s*초|빠른|느린|시간"),
    "resolution": re.compile(r"해상도|\bdpi\b"),
    "weight": re.compile(r"무게|중량|\bkg\b|무거운|가벼운"),
    "noise": re.compile(r"소음|\bdB\b"),
    "power": re.compile(r"전력|소비\s*전력"),
    "count": re.compile(
        r"몇\s*개|개수|저장\s*(?:가능|할)|[가-힣A-Za-z]\s*수(?:는|를|가|도)?(?![가-힣])(?!\s*(?:있|없))"
    ),
    "life": re.compile(r"수명|출력\s*가능|몇\s*페이지"),
    "size": re.compile(r"크기|치수|규격|사이즈"),
}
# 절차·설치·설정·문제 해결·조건부 절차 — 사양 판단 범위 밖(기존 RAG fallback)
PROCEDURAL = re.compile(
    r"어떻게\s*(?!되)|방법|절차|순서|단계|메뉴|하려면|주의|설치|초기\s*설정|"
    r"설정(?:하|해|은|을|했)|변경(?:하|해)|해결|문제|오류|원인|눌러|저장하려|"
    r"연결(?:하|할|해)|전화선|케이블|꽂|"
    r"않을\s*(?:때|경우)|않는\s*경우|않으면|하지\s*않고|사용하지\s*않"
)
CROSS_SOURCE = re.compile(r"설명서|매뉴얼|QSG|퀵|빠른\s*설정|가이드")

_FEATURE = frozenset({"feature"})


def asked_dims(question: str) -> set[str]:
    return {d for d, rx in Q_DIMS.items() if rx.search(question)}


def fact_dims(attr: str, units: list[str] | None = None, value: str = "") -> set[str]:
    """사실 항목의 차원: 항목명(공백 제거)·단위·값에서 구한다. 어디에도 해당하지 않으면 {'feature'}(기능·목록형)."""
    a = re.sub(r"\s+", "", attr or "")
    u = " ".join(units or [])
    v = value or ""
    out: set[str] = set()
    if re.search(r"속도|시간", a) or re.search(r"ipm|ppm|cpm|초|bps", u):
        out.add("speed")
    if "해상도" in a or "dpi" in u:
        out.add("resolution")
    if "무게" in a or "kg" in u:
        out.add("weight")
    if "크기" in a or "치수" in a:
        out |= {"size", "extent"}
        if re.search(r"\d\s*kg", v):
            out.add("weight")
    if "소음" in a or "dB" in u:
        out.add("noise")
    if "전력" in a:
        out.add("power")
    if re.search(r"용지함|급지대|급지|메모리|용량", a) or re.search(r"(?:매|MB)", u):
        out.add("capacity")
    if re.search(r"다이얼|브로드캐스팅", a):
        out.add("count")
    if re.search(r"수명|토너|드럼|잉크", a) or "페이지" in u:
        out.add("life")
    if re.search(r"용지크기|지원용지|사용가능용지", a):
        out |= {"size"}
    return out or set(_FEATURE)


def compatible(asked: set[str], fact: set[str]) -> bool:
    """묻는 차원이 없으면(기능 지원 여부 등) 일치로 본다. 사실이 수치 차원을 갖는데(매수·속도·해상도…) 질문이 다른 차원만 물으면 불일치.

    기능·목록형 사실({'feature'}: 디스플레이 종류, 인터페이스, Scan To 등)은 차원이 없으므로 이 검사로 버리지 않는다
    (복합 질문의 다른 하위 요구사항일 수 있다). 이 경우 항목명이 질문에 실제로 나왔는지는 엔진의 별칭·항목명 매칭이 맡는다.
    """
    if not asked or fact == _FEATURE:
        return True
    return bool(asked & fact)


def procedural_reason(question: str) -> str | None:
    if PROCEDURAL.search(question):
        return "procedural"
    if CROSS_SOURCE.search(question):
        return "cross_source"
    return None


def uncovered(asked: set[str], accepted_dims: list[set[str]]) -> set[str]:
    """묻는 차원 중 받아들인 항목 어느 것도 다루지 않는 것(복합 질문의 일부만 판단 가능한 경우)."""
    covered: set[str] = set().union(*accepted_dims) if accepted_dims else set()
    return (
        {d for d in asked if d not in covered and d not in {"size"}}
        if accepted_dims
        else set(asked)
    )
