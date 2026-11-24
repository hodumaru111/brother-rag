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
from brag.models import extract_models
from brag.runtime import Deadline
from brag.schemas import Chunk, LLMCall

NONE_TOKEN = "NONE"
_NUM = re.compile(r"\d+(?:\.\d+)?")
_PICKS = re.compile(r"^\s*\d+(?:\s*,\s*\d+)*\s*$")  # 리랭킹 출력 형식: "3, 1, 7" 한 줄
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
) -> tuple[list[Chunk], list[LLMCall], bool]:
    """(선택한 청크 최대 keep 개, 호출 기록, 선택 성공 여부).

    출력이 "3, 1, 7" 형식이 아니거나, 후보 밖 번호·중복이 하나라도 있으면 실패로 보고 원래 순위를 쓴다
    (잘못된 출력이 유효한 재정렬처럼 기록되지 않게, #75 B 리뷰). 고른 수가 keep 보다 적으면 원래 순위로 채운다.
    """
    if len(chunks) <= 1:
        return chunks[:keep], [], False
    text = load_template(prompt).format(
        question=question.strip(),
        models=_models_label(models),
        keep=keep,
        context=_candidate_context(chunks, max_chars),
    )
    try:
        out, calls = client.complete(text, deadline, purpose="rerank")
    except LLMError as e:
        return chunks[:keep], e.calls, False
    line = out.strip()
    if not _PICKS.match(line):
        return chunks[:keep], calls, False
    picked = [int(x) - 1 for x in line.split(",")]
    if len(set(picked)) != len(picked) or not all(0 <= i < len(chunks) for i in picked):
        return chunks[:keep], calls, False
    order = picked + [i for i in range(len(chunks)) if i not in picked]
    return [chunks[i] for i in order[:keep]], calls, True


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
