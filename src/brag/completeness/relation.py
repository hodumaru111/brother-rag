"""F2 Relation-aware Completeness Check — 질문 요구 ↔ 선택 근거 ↔ 초안 답변의 관계를 구조적으로 점검한다. LLM 호출 0.

무엇을 점검하나(모두 문자열·청크 메타데이터 관계이며 의미 검증이 아니다):
- model_not_in_answer   : 질문의 모델이 여럿인데 답에 이름이 없는 모델이 있다(존재 여부만 본다. 이름 없이 '모두'로 쓴 답도 걸린다).
- model_without_context : 질문 모델의 [적용 모델] 근거가 생성 컨텍스트에 하나도 없다 — 근거 부족. 답이 지어낸 값일 위험 신호.
- sentence_model_mismatch: 답의 한 문장이 모델 A 를 말하는데 그 문장이 인용한 근거가 모두 A 를 적용 모델로 갖지 않는다(다른 모델 사양 혼입 의심).
                           문서 단위 태깅(model_tag_source=document)은 모델 구분 보증이 아니므로 제외한다.
- condition_unlinked    : 인용 근거 안에 질문 핵심어와 겹치는 예외·제한 문장(constraints.CUES)이 있는데 답에 그 내용이 없다.
- footnote_unlinked     : 인용 근거의 각주(측정 기준)가 답에 없다(기존 footnote_notes 와 같은 규칙).
- premise_unaddressed   : 질문이 제시한 값이 답 어디에도 나오지 않는다(확인형 질문).
- evidence_dropped      : 기존 selector 요구사항 중 사실은 저장소에 있으나 컨텍스트에 없는 것이 있다(검색·조립 단계 손실).

결과는 (a) 위험 신호로 F3 선택 검증의 입력이 되고, (b) 옵션 attach 가 켜져 있으면 condition_unlinked 의 **근거 원문 문장 그대로**를
'※ 근거 조건:' 줄로 덧붙인다(footnote_notes 와 같은 방식 — 새 사실·새 인용을 만들지 않고, 인용한 청크의 문장만).
'구조적으로 연결됐다'는 것이 '의미상 맞다'는 뜻이 아님을 기록에 남기기 위해 finding 은 kind="structural" 로 표시한다.
평가셋의 정답 정보·문항 ID 를 받지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from brag.completeness.spec import QuestionSpec
from brag.generate.generator import parse_citations
from brag.reason.constraints import CUES
from brag.reason.footnote import footnote_notes
from brag.reason.select import qrel, question_terms
from brag.schemas import Chunk

_SENT = re.compile(r"(?<=[.!?。])\s+|\n+")
_MODEL = re.compile(r"(?:HL|DCP|MFC)-\w+")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
_CLAUSE_SPLIT = re.compile(r"(?<=[.!?。])\s+|[\n•·]+|\s{2,}")


@dataclass(frozen=True)
class Finding:
    code: str
    detail: str = ""
    sentence: str | None = None  # condition_unlinked: 근거 원문 문장
    kind: str = "structural"  # 의미 검증이 아님


def _compact(s: str) -> str:
    return re.sub(r"\s+", "", s).lower()


def _short(model: str) -> str:
    return model.split("-", 1)[-1]  # DCP-T730DW → T730DW (답이 약칭을 써도 존재로 본다)


def _has_model(text_compact: str, model: str) -> bool:
    return _compact(model) in text_compact or _compact(_short(model)) in text_compact


def _nums(s: str) -> set[str]:
    return {n.replace(",", "") for n in _NUM.findall(s)}


def check(
    spec: QuestionSpec,
    draft: str,
    chunks: Sequence[Chunk],
    question: str,
    req_statuses: Sequence[str] = (),
) -> list[Finding]:
    """draft = [번호] 인용이 붙은 초안 원문, chunks = 프롬프트 번호 순서의 생성 컨텍스트."""
    out: list[Finding] = []
    body = _compact(re.sub(r"\[\s*\d+(?:\s*[,，]\s*\d+)*\s*\]", "", draft))
    if spec.multi_model:
        for m in spec.models:
            if not _has_model(body, m):
                out.append(Finding("model_not_in_answer", m))
    for m in spec.models:
        if not any(m in c.applicable_models for c in chunks):
            out.append(Finding("model_without_context", m))

    # 문장 단위: 문장이 말한 모델 ↔ 그 문장이 인용한 근거의 적용 모델
    for sent in _SENT.split(draft):
        said = set(_MODEL.findall(sent))
        idx = parse_citations(sent, len(chunks))
        if not said or not idx:
            continue
        cited = [chunks[i] for i in idx]
        if any(c.model_tag_source == "document" for c in cited):
            continue  # 문서 전체 태깅은 모델별 보증이 아님
        if all(not (said & set(c.applicable_models)) for c in cited):
            out.append(
                Finding("sentence_model_mismatch", ",".join(sorted(said)), sent.strip()[:120])
            )

    cited_all = [chunks[i] for i in parse_citations(draft, len(chunks))]
    clean = re.sub(r"\s*\[\s*\d+(?:\s*[,，]\s*\d+)*\s*\]", "", draft)
    terms = question_terms(question)
    seen: set[str] = set()
    for c in cited_all:
        if spec.models and not set(spec.models) & set(c.applicable_models):
            continue
        for sent in _CLAUSE_SPLIT.split(c.text):
            sent = re.sub(r"\s+", " ", sent).strip()
            key = _compact(sent)
            if not 8 <= len(sent) <= 400 or not CUES.search(sent) or key in seen:
                continue
            if qrel(sent + " " + c.title, terms) < 0.15 or not any(
                len(t) >= 3 and t in key for t in terms
            ):
                continue
            seen.add(key)
            cues = [_compact(m.group(0)) for m in CUES.finditer(sent)]
            covered = key[:12] in _compact(clean) or any(
                c in _compact(clean) for c in cues
            )  # 조건 표현(예: '한 번에 1매')이 하나라도 답에 그대로 있으면 연결된 것으로 본다
            if not covered:
                out.append(Finding("condition_unlinked", c.chunk_id, sent[:160]))
    added = footnote_notes(clean, cited_all)
    if added != clean:
        out.append(Finding("footnote_unlinked", added[len(clean) :].strip()[:160]))

    clean_nums = _nums(clean)
    for v in spec.premise:
        num = _NUM.match(v)
        if num and num.group(0).replace(",", "") not in clean_nums:
            out.append(Finding("premise_unaddressed", v))
    if any(s == "MISSING" for s in req_statuses):
        out.append(Finding("evidence_dropped", f"{sum(1 for s in req_statuses if s == 'MISSING')}"))
    return out


def append_conditions(answer: str, findings: Sequence[Finding], max_items: int = 2) -> str:
    """condition_unlinked 의 근거 원문 문장을 '※ 근거 조건:' 줄로 덧붙인다. 해당 없으면 answer 그대로."""
    add: list[str] = []
    for f in findings:
        if f.code != "condition_unlinked" or not f.sentence:
            continue
        if _compact(f.sentence)[:12] in _compact(answer) or f.sentence in add:
            continue
        add.append(f.sentence)
        if len(add) >= max_items:
            break
    if not add:
        return answer
    return answer.rstrip() + "\n" + "\n".join(f"※ 근거 조건: {s}" for s in add)
