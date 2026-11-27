"""근거 있는 사실의 부정 검사 (LLM 호출 0, 사후 점검용 휴리스틱).

결정론 판단에서 '확인됨(TRUE)' 인 (모델 × 항목) 이 있는데, 생성 답변이 그 모델·항목을 언급하면서 값을 말하지 않고
'없다·확인되지 않는다·기재되지 않았다' 로 부정하는 문장을 찾는다. 공식 채점에서 사실 부정은 그 사실을 0점 처리하므로
G1(기록·trace 점검)과 오프라인 분석에서 의심 사례를 걸러내는 데 쓴다. 의미 판정이 아닌 문자열 휴리스틱이라 '의심' 으로만 보고하며,
생성 경로를 바꾸거나 답변을 고치지 않는다(기본 동작 변화 없음).
"""

from __future__ import annotations

import re

from brag.reason.engine import TRUE, Verdict, compact

NEGATION = re.compile(
    r"확인되지\s*않|확인할\s*수\s*없|기재되지\s*않|명시되지\s*않|없습니다|없으며|없고|"
    r"지원하지\s*않|제공하지\s*않|알\s*수\s*없|찾을\s*수\s*없|해당\s*사항\s*없"
)
_SENT = re.compile(r"(?<=[.!?。])\s+|\n+")
_VALUE_TOKEN = re.compile(r"\d[\d,.]*|[A-Za-z][A-Za-z0-9+\-]{2,}")


def _value_tokens(value: str) -> set[str]:
    return {t.lower().replace(",", "") for t in _VALUE_TOKEN.findall(value or "")}


def negated_confirmed(answer: str, verdict: Verdict) -> list[dict]:
    """확인됨(TRUE) 요구사항을 부정하는 것으로 보이는 답변 문장. 값 토큰이 문장에 있으면(값을 말함) 제외한다."""
    plan = verdict.plan
    out: list[dict] = []
    sents = [s.strip() for s in _SENT.split(answer or "") if s.strip()]
    for r in verdict.rows:
        cl = plan.clauses[r["clause"]]
        if cl.aux or cl.negate or r["state"] != TRUE:
            continue  # 없음을 묻는 절은 부정 표현이 정답일 수 있다
        names = {compact(k).lower() for k in cl.key} | {compact(t).lower() for t in cl.terms}
        names |= {compact(c.attr_raw).lower() for c in r["cells"] if c.attr_raw}
        vals = set().union(*(_value_tokens(c.value) for c in r["cells"])) if r["cells"] else set()
        for s in sents:
            sc = compact(s).lower()
            if r["model"].lower() not in sc and len(plan.models) > 1:
                continue
            if not any(n and n in sc for n in names) or not NEGATION.search(s):
                continue
            if vals and any(v in sc.replace(",", "") for v in vals):
                continue  # 값을 함께 말했다 → 부정이 아니라 조건 설명일 수 있다
            out.append({"model": r["model"], "clause": cl.key[0], "sentence": s[:160]})
            break
    return out
