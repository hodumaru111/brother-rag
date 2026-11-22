"""근거 기반 답변 생성·거부 (역할 C).

입력: 질문, 최종 검색 단계의 청크(순위순), 질문 모델.
출력: GenerationResult — PipelineResult 의 answer·citations·status·llm_calls·error_* 에 그대로 옮긴다.

규칙 (docs/API.md 인용 구성, docs/EXPERIMENTS.md 1단계):
- 근거 청크가 없으면 LLM 을 부르지 않고 정상 거부(insufficient_evidence).
- 질문당 LLM 1회 (재시도는 call_with_retry 의 1회만).
- 모델이 "INSUFFICIENT_EVIDENCE" **만** 출력하면 정상 거부. 토큰 뒤에 다른 내용이 붙었거나
  빈 응답이면 형식 위반 -> generation_error (정상 거부·답변 어느 쪽으로도 세지 않는다).
- 답변의 [번호] 인용은 이번에 넣은 근거로만 되돌린다. 유효한 인용이 하나도 없거나,
  넣지 않은 근거 번호(범위 밖)를 하나라도 인용하면 generation_error
  (없는 출처를 단 주장이 섞인 답변을 내보내지 않는다) — 정상 거부로 세지 않는다.
- LLM 호출 실패는 generation_error, 시간 한도 초과는 timeout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from brag.generate.llm import LLMClient, LLMError, MissingTokenUsageError
from brag.generate.prompt import build_prompt
from brag.runtime import Deadline
from brag.schemas import Chunk, LLMCall, Status

INSUFFICIENT_TOKEN = "INSUFFICIENT_EVIDENCE"
_CITE = re.compile(r"\[\s*(\d+(?:\s*[,，]\s*\d+)*)\s*\]")
_SPACE_BEFORE_PUNCT = re.compile(r"[ \t]+([.,。!?)\]])")
_MULTI_SPACE = re.compile(r"[ \t]{2,}")


@dataclass
class GenerationResult:
    status: Status
    answer: str = ""
    citations: list[str] = field(default_factory=list)  # chunk_id, 등장 순서, 중복 제거
    llm_calls: list[LLMCall] = field(default_factory=list)
    error_stage: str | None = None
    error_message: str | None = None


def _cited_numbers(text: str) -> list[int]:
    return [int(num) for m in _CITE.finditer(text) for num in re.split(r"[,，]", m.group(1))]


def invalid_citations(text: str, n_chunks: int) -> list[int]:
    """넣지 않은 근거 번호 (1~n_chunks 밖). 등장 순서, 중복 제거."""
    out: list[int] = []
    for num in _cited_numbers(text):
        if not 1 <= num <= n_chunks and num not in out:
            out.append(num)
    return out


def parse_citations(text: str, n_chunks: int) -> list[int]:
    """'[1]', '[1, 3]' 형태의 근거 번호 → 0부터 시작하는 인덱스 (범위 밖 번호는 버림)."""
    out: list[int] = []
    for m in _CITE.finditer(text):
        for num in re.split(r"[,，]", m.group(1)):
            i = int(num) - 1
            if 0 <= i < n_chunks and i not in out:
                out.append(i)
    return out


def strip_citation_marks(text: str) -> str:
    """답변 본문에서 [번호] 표시를 지운다 (근거 위치는 evidence 로 따로 전달)."""
    text = _CITE.sub("", text)
    text = _SPACE_BEFORE_PUNCT.sub(r"\1", text)
    return "\n".join(_MULTI_SPACE.sub(" ", line).rstrip() for line in text.splitlines()).strip()


def is_insufficient(text: str) -> bool:
    """응답 전체가 거부 토큰 하나뿐인지 (앞뒤 공백·마크다운 강조·따옴표·마침표는 허용)."""
    return text.strip().strip("*`\"'. \n") == INSUFFICIENT_TOKEN


def generate_answer(
    question: str,
    chunks: list[Chunk],
    models: list[str],
    deadline: Deadline,
    client: LLMClient,
    prompt_version: str,
) -> GenerationResult:
    if not chunks:
        return GenerationResult(status=Status.INSUFFICIENT_EVIDENCE, error_stage="no_chunks")

    prompt = build_prompt(prompt_version, question, models, chunks)
    try:
        text, calls = client.complete(prompt, deadline, purpose="generate")
    except LLMError as e:
        return GenerationResult(
            status=Status.TIMEOUT if e.is_timeout else Status.GENERATION_ERROR,
            llm_calls=e.calls,
            error_stage="usage" if isinstance(e.cause, MissingTokenUsageError) else "generate",
            error_message=str(e),
        )

    if is_insufficient(text):
        return GenerationResult(status=Status.INSUFFICIENT_EVIDENCE, llm_calls=calls)
    if not text.strip() or INSUFFICIENT_TOKEN in text:
        return GenerationResult(
            status=Status.GENERATION_ERROR,
            llm_calls=calls,
            error_stage="format",
            error_message="빈 응답" if not text.strip() else "거부 토큰과 다른 내용이 섞인 응답",
        )

    bad = invalid_citations(text, len(chunks))
    if bad:
        return GenerationResult(
            status=Status.GENERATION_ERROR,
            llm_calls=calls,
            error_stage="citation",
            error_message=f"넣지 않은 근거 번호 인용: {bad[:5]} (근거 {len(chunks)}개)",
        )
    idx = parse_citations(text, len(chunks))
    answer = strip_citation_marks(text)
    if not idx or not answer:
        return GenerationResult(
            status=Status.GENERATION_ERROR,
            llm_calls=calls,
            error_stage="citation",
            error_message="유효한 근거 번호가 없는 답변",
        )
    return GenerationResult(
        status=Status.ANSWERED,
        answer=answer,
        citations=[chunks[i].chunk_id for i in idx],
        llm_calls=calls,
    )
