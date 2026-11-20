"""근거 기반 답변 생성·거부 (역할 C).

입력: 질문, 최종 검색 단계의 청크(순위순), 질문 모델.
출력: GenerationResult — PipelineResult 의 answer·citations·status·llm_calls·error_* 에 그대로 옮긴다.

규칙 (docs/API.md 인용 구성, docs/EXPERIMENTS.md 1단계):
- 근거 청크가 없으면 LLM 을 부르지 않고 정상 거부(insufficient_evidence).
- 질문당 LLM 1회 (재시도는 call_with_retry 의 1회만).
- 모델이 "INSUFFICIENT_EVIDENCE" 만 출력하면 정상 거부.
- 답변의 [번호] 인용은 이번에 넣은 근거로만 되돌린다. 유효한 인용이 하나도 없으면
  generation_error (근거 없는 단정 방지) — 정상 거부로 세지 않는다.
- LLM 호출 실패는 generation_error, 시간 한도 초과는 timeout.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from brag.generate.llm import LLMClient, LLMError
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
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    return bool(lines) and lines[0].strip("*`\"' ") == INSUFFICIENT_TOKEN and not _CITE.search(text)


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
            error_stage="generate",
            error_message=str(e),
        )

    if not text.strip() or is_insufficient(text):
        return GenerationResult(status=Status.INSUFFICIENT_EVIDENCE, llm_calls=calls)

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
