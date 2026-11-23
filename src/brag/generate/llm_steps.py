"""생성 전후의 추가 LLM 단계 (역할 C, 모두 설정으로 켜고 끔. 기본 꺼짐).

- decompose: 여러 항목을 묻는 질문을 검색어 여러 개로 나눈다 (optimization.rewrite, method=llm)
- select: 검색 후보 중 질문에 필요한 근거를 LLM 이 골라 순서를 정한다 (optimization.llm_rerank)
- verify: 초안 답변을 근거와 대조해 고친 최종 답을 만든다 (optimization.verify)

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
from brag.generate.prompt import DOCUMENT_TAG_NOTE, NO_MODEL_LABEL, load_template, normalize_text
from brag.runtime import Deadline
from brag.schemas import Chunk, LLMCall

NONE_TOKEN = "NONE"
_NUM = re.compile(r"\d+")
_BULLET = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s*")


def _models_label(models: list[str]) -> str:
    return ", ".join(models) if models else NO_MODEL_LABEL


def decompose(
    question: str,
    client: LLMClient,
    deadline: Deadline,
    *,
    prompt: str,
    max_queries: int,
) -> tuple[list[str], list[LLMCall]]:
    """[원 질문, 하위 검색어...] 반환 (원 질문이 항상 처음). 나눌 필요가 없거나 실패하면 [원 질문]."""
    text = load_template(prompt).format(question=question.strip(), max_queries=max_queries)
    try:
        out, calls = client.complete(text, deadline, purpose="rewrite")
    except LLMError as e:
        return [question], e.calls
    queries = [question]
    for line in out.splitlines():
        q = _BULLET.sub("", line).strip().strip("\"'`")
        if not q or q.upper() == NONE_TOKEN or q in queries:
            continue
        queries.append(q)
        if len(queries) > max_queries:
            break
    return queries, calls


def _candidate_context(chunks: list[Chunk], max_chars: int) -> str:
    blocks = []
    for i, c in enumerate(chunks, start=1):
        head = c.title if not c.section else f"{c.title} / {c.section}"
        models = ", ".join(c.applicable_models)
        if c.model_tag_source == "document":
            models = f"{models} {DOCUMENT_TAG_NOTE}"
        body = normalize_text(c.text)[:max_chars]
        blocks.append(f"[{i}] {head}\n[적용 모델] {models}\n{body}")
    return "\n\n".join(blocks)


def select(
    question: str,
    models: list[str],
    chunks: list[Chunk],
    client: LLMClient,
    deadline: Deadline,
    *,
    prompt: str,
    keep: int,
    max_chars: int,
) -> tuple[list[Chunk], list[LLMCall]]:
    """후보 중 LLM 이 고른 순서대로 최대 keep 개. 모자라면 원래 순위로 채우고, 실패하면 원래 순위 그대로."""
    if len(chunks) <= 1:
        return chunks[:keep], []
    text = load_template(prompt).format(
        question=question.strip(),
        models=_models_label(models),
        keep=keep,
        context=_candidate_context(chunks, max_chars),
    )
    try:
        out, calls = client.complete(text, deadline, purpose="rerank")
    except LLMError as e:
        return chunks[:keep], e.calls
    picked: list[int] = []
    for m in _NUM.finditer(out):
        i = int(m.group()) - 1
        if 0 <= i < len(chunks) and i not in picked:
            picked.append(i)
    order = picked + [i for i in range(len(chunks)) if i not in picked]
    return [chunks[i] for i in order[:keep]], calls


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
