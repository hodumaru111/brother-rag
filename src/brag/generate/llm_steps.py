"""생성 전후의 추가 LLM 단계 (역할 C, 모두 설정으로 켜고 끔. 기본 꺼짐).

- decompose: 여러 항목을 묻는 질문을 검색어 여러 개로 나눈다 (optimization.rewrite, method=llm)
- verify: 초안 답변을 근거와 대조해 고친 최종 답을 만든다 (optimization.verify)
- repair_citations: 인용 형식 오류가 난 답변의 근거 번호만 바로잡는다 (optimization.citation_repair)

LLM 리랭킹(optimization.llm_rerank)은 B 의 brag.retrieve.llm_rerank.LLMReranker(#74)를 pipeline 이 직접 부른다.

규칙
- 호출은 모두 LLMClient.complete(= call_with_retry) 를 거치고, 실패한 시도까지 LLMCall 로 돌려준다
  (응답 usage 에 이번 요청의 생성형 호출을 빠짐없이 합산, docs/API.md).
- 단계가 실패하거나 시간이 모자라면 예외를 던지지 않고 원래 입력으로 돌아간다(질문 단위 오류를 만들지 않음).
  최종 답의 인용·거부 검증은 generator 가 그대로 한다.
- 프롬프트는 prompts/<이름>.md 로만 관리하고, 특정 평가 문항의 문구를 넣지 않는다.
"""

from __future__ import annotations

import re

from brag.generate.llm import LLMClient, LLMError
from brag.generate.prompt import NO_MODEL_LABEL, load_template
from brag.models import extract_models
from brag.runtime import Deadline
from brag.schemas import LLMCall

NONE_TOKEN = "NONE"
_NUM = re.compile(r"\d+(?:\.\d+)?")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


def _models_label(models: list[str]) -> str:
    return ", ".join(models) if models else NO_MODEL_LABEL


def keeps_scope(query: str, question: str) -> bool:
    """하위 검색어가 원질문에 없는 모델 코드나 숫자(값·조건)를 새로 넣지 않았는지 (#75 B 리뷰).

    검색 필터는 원질문의 모델을 쓰지만, 검색어에 다른 모델·값이 들어가면 그 쪽으로 후보가 쏠린다.
    """
    q_models = {m.code or m.raw for m in extract_models(query)}
    if not q_models <= {m.code or m.raw for m in extract_models(question)}:
        return False
    return set(_NUM.findall(query)) <= set(_NUM.findall(question))


def decompose(
    question: str,
    client: LLMClient,
    deadline: Deadline,
    *,
    prompt: str,
    max_queries: int,
) -> tuple[list[str], list[LLMCall], int]:
    """([원 질문, 하위 검색어...], 호출 기록, 버린 검색어 수). 원 질문이 항상 처음.

    원질문에 없는 모델 코드·숫자를 넣은 검색어는 버린다. 나눌 필요가 없거나 실패하면 [원 질문].
    """
    text = load_template(prompt).format(question=question.strip(), max_queries=max_queries)
    try:
        out, calls = client.complete(text, deadline, purpose="rewrite")
    except LLMError as e:
        return [question], e.calls, 0
    queries, dropped = [question], 0
    for line in out.splitlines():
        q = _BULLET.sub("", line).strip().strip("\"'`")
        if not q or q.upper() == NONE_TOKEN or q in queries:
            continue
        if not keeps_scope(q, question):
            dropped += 1
            continue
        queries.append(q)
        if len(queries) > max_queries:
            break
    return queries, calls, dropped


def verify(
    question: str,
    models: list[str],
    context: str,
    draft: str,
    client: LLMClient,
    deadline: Deadline,
    *,
    prompt: str,
) -> tuple[str, list[LLMCall]]:
    """(최종 답 텍스트, 호출 기록). 실패하거나 빈 응답이면 초안 그대로."""
    text = load_template(prompt).format(
        question=question.strip(),
        models=_models_label(models),
        context=context,
        draft=draft.strip(),
    )
    try:
        out, calls = client.complete(text, deadline, purpose="other")
    except LLMError as e:
        return draft, e.calls
    return (out if out.strip() else draft), calls


def repair_citations(
    question: str,
    models: list[str],
    context: str,
    answer: str,
    client: LLMClient,
    deadline: Deadline,
    *,
    prompt: str,
) -> tuple[str | None, list[LLMCall]]:
    """(근거 번호를 바로잡은 답 텍스트, 호출 기록). 실패하거나 빈 응답이면 None (원래 오류 그대로)."""
    text = load_template(prompt).format(
        question=question.strip(),
        models=_models_label(models),
        context=context,
        draft=answer.strip(),
    )
    try:
        out, calls = client.complete(text, deadline, purpose="other")
    except LLMError as e:
        return None, e.calls
    return (out if out.strip() else None), calls


def can_skip_decomposition(question: str, settings: dict | None) -> bool:
    """Opt-in single-model lookup gate; compound/conditional requests keep LLM rewrite."""
    if not settings or not settings.get("enabled"):
        return False
    from brag.models import extract_models, in_scope_codes

    mentions = extract_models(question)
    return (
        len(set(in_scope_codes(question))) == 1
        and all(m.in_scope for m in mentions)
        and len(question) <= settings["max_chars"]
        and not re.search(settings["complex_pattern"], question)
    )
