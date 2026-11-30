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
- 거부 토큰 대신 "설명서에서 확인되지 않습니다" 같은 문장만으로 답한 경우(모든 문장이 '못 찾음'
  표현)는 아무것도 답하지 않은 것이므로 정상 거부로 바꾼다 (error_stage="not_found_answer").
  일부 항목에라도 답한 복합 답변은 그대로 답변이다 (프롬프트 v2·v4 규칙 5).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from brag.generate import llm_steps
from brag.generate.llm import LLMClient, LLMError
from brag.generate.prompt import build_prompt, format_context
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
    trace: dict = field(default_factory=dict)  # 생성 완결성 후보(F2·F3)의 점검 기록. 기본 비어 있음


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


# 프롬프트 규칙 5 의 안내 문구("설명서에서 확인되지 않습니다")와 같은 뜻의 '못 찾음' 서술로 끝나는 문장.
# 문장 끝 서술형만 본다: "용지가 확인되지 않으면 다시 넣으세요" 같은 절차 문장은 답변이다.
_NOT_FOUND_END = re.compile(
    r"(확인되지\s*않|확인할\s*수\s*없|찾을\s*수\s*없|근거가\s*없)(습니다|다|음)\s*[.。!]*$"
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。])\s+|\n+")


# 부분 답변 유지(generation.keep_partial_answer, 기본 꺼짐): 한 문장 안에서 확인된 서술("…지만", "…있습니다" 등)이
# 먼저 나오고 뒤에 '못 찾음'이 오면 그 답은 부분 답변이다. 예) "라벨은 수동 슬롯 유형에 포함되지만, 여러 장 적재는 확인되지 않습니다"
_CONFIRMED_THEN_NOT_FOUND = re.compile(
    r"(지만|으나|이나,|이며|있고|있습니다|합니다|입니다)[^.]*?(확인되지|찾을 수 없|나와 있지)"
)


def is_not_found_only(answer: str, keep_partial: bool = False) -> bool:
    """인용 표시를 뺀 답변의 모든 문장이 '못 찾음' 서술인지 (= 질문의 어느 항목에도 답하지 않음).

    keep_partial=True 이면 확인된 서술 뒤에 '못 찾음'이 붙은 문장이 있을 때 거부로 보지 않는다.
    """
    sentences = [s.strip(" -*•\t") for s in _SENTENCE_SPLIT.split(answer) if s.strip(" -*•\t.。")]
    only = bool(sentences) and all(_NOT_FOUND_END.search(s) for s in sentences)
    if only and keep_partial and _CONFIRMED_THEN_NOT_FOUND.search(answer):
        return False
    return only


def _citations_ok(text: str, n_chunks: int) -> bool:
    """거부 토큰이 섞이지 않았고, 넣은 근거 번호만 하나 이상 인용한 답변인지."""
    return (
        INSUFFICIENT_TOKEN not in text
        and not invalid_citations(text, n_chunks)
        and bool(parse_citations(text, n_chunks))
    )


def generate_answer(
    question: str,
    chunks: list[Chunk],
    models: list[str],
    deadline: Deadline,
    client: LLMClient,
    prompt_version: str,
    verify_prompt: str | None = None,
    repair_prompt: str | None = None,
    repair_min_remaining_s: float = 0.0,
    prompt_options: dict | None = None,
    observe_context: bool = False,
    keep_partial: bool = False,
    draft_gate: Callable[[str, list[Chunk]], dict | None] | None = None,
    gate_verify_prompt: str | None = None,
    verify_accept: Callable[[str, str, list[Chunk]], bool] | None = None,
) -> GenerationResult:
    """verify_prompt 가 있으면 초안(거부 토큰이 아닐 때)을 근거와 대조해 고친 답으로 바꾼 뒤 같은 검증을 한다.

    keep_partial 이면 확인된 서술 뒤에 '못 찾음'이 붙은 부분 답변을 not_found_answer 거부로 바꾸지 않는다.

    draft_gate(생성 완결성 F2·F3, 기본 None)가 있으면 거부 토큰이 아닌 초안마다 불러 {"verify": bool, ...} 를 받고,
    verify_prompt 가 없을 때 verify 가 True 면 gate_verify_prompt 로 **그 질문만** 검증한다(verify_accept 가 거부하면 초안 유지).
    gate 가 None 이면 기존 동작과 완전히 같다. gate 의 기록은 GenerationResult.trace["gc"] 로 나간다.

    repair_prompt 가 있으면, 최종 답이 인용 형식 오류(번호 없음·넣지 않은 번호)일 때만 근거 번호를 바로잡는
    호출을 한 번 한다. 고친 답도 같은 검증을 거치고, 여전히 틀리면 원래대로 generation_error 다.
    """
    if not chunks:
        return GenerationResult(status=Status.INSUFFICIENT_EVIDENCE, error_stage="no_chunks")

    prompt = (
        build_prompt(prompt_version, question, models, chunks, options=prompt_options)
        if prompt_options
        else build_prompt(prompt_version, question, models, chunks)
    )
    if observe_context:
        from brag.subq.instrumentation import record_generation

        record_generation(chunks, prompt)
    try:
        text, calls = client.complete(prompt, deadline, purpose="generate")
    except LLMError as e:
        return GenerationResult(
            status=Status.TIMEOUT if e.is_timeout else Status.GENERATION_ERROR,
            llm_calls=e.calls,
            error_stage="generate",
            error_message=str(e),
        )

    gate_info: dict | None = None
    if draft_gate is not None and text.strip() and not is_insufficient(text):
        try:
            gate_info = draft_gate(text, chunks)
        except Exception as e:  # noqa: BLE001 - 점검 실패가 답변을 막지 않는다(기존 경로로 진행)
            gate_info = {"error": f"{type(e).__name__}: {e}"[:200]}
    selective = (
        verify_prompt is None
        and bool(gate_info and gate_info.get("verify"))
        and gate_verify_prompt is not None
    )
    vprompt = gate_verify_prompt if selective else verify_prompt
    gc_trace = {"gc": gate_info} if gate_info is not None else {}
    if vprompt and text.strip() and not is_insufficient(text) and not deadline.expired():
        draft = text
        deadline.begin("verify")
        text, vcalls = llm_steps.verify(
            question, models, format_context(chunks), draft, client, deadline, prompt=vprompt
        )
        calls = calls + vcalls
        if selective:
            assert gate_info is not None
            gate_info["verified"] = True
            if (
                verify_accept is not None
                and not is_insufficient(text)
                and not verify_accept(draft, text, chunks)
            ):
                text = draft  # 근거·초안에 없는 숫자가 새로 생겼다 → 공백을 지어 메운 답으로 보고 버린다
                gate_info["verify_rejected"] = "ungrounded_number"
        # 검증 답이 인용 형식을 어기면(범위 밖 번호·인용 없음·거부 토큰 섞임) 형식이 맞는 초안을 쓴다
        if not is_insufficient(text) and not _citations_ok(text, len(chunks)):
            if _citations_ok(draft, len(chunks)):
                text = draft

    if (
        repair_prompt
        and text.strip()
        and not is_insufficient(text)
        and INSUFFICIENT_TOKEN not in text
        and not _citations_ok(text, len(chunks))
        and deadline.remaining() > repair_min_remaining_s
    ):
        deadline.begin("repair")
        fixed, rcalls = llm_steps.repair_citations(
            question, models, format_context(chunks), text, client, deadline, prompt=repair_prompt
        )
        calls = calls + rcalls
        if fixed is not None and (is_insufficient(fixed) or _citations_ok(fixed, len(chunks))):
            text = fixed

    if is_insufficient(text):
        return GenerationResult(
            status=Status.INSUFFICIENT_EVIDENCE, llm_calls=calls, trace=gc_trace
        )
    if not text.strip() or INSUFFICIENT_TOKEN in text:
        return GenerationResult(
            status=Status.GENERATION_ERROR,
            llm_calls=calls,
            trace=gc_trace,
            error_stage="format",
            error_message="빈 응답" if not text.strip() else "거부 토큰과 다른 내용이 섞인 응답",
        )

    # 범위 밖 인용은 '못 찾음' 판정보다 먼저 본다: "확인되지 않습니다 [9]" 도 generation_error (#73 B 리뷰)
    bad = invalid_citations(text, len(chunks))
    if bad:
        return GenerationResult(
            status=Status.GENERATION_ERROR,
            llm_calls=calls,
            trace=gc_trace,
            error_stage="citation",
            error_message=(
                f"넣지 않은 근거 번호 인용: {bad[:5]} (근거 {len(chunks)}개; "
                f"유효 인용 {len(parse_citations(text, len(chunks)))}개 / 전체 인용 {len(_cited_numbers(text))}개)"
            ),
        )
    answer = strip_citation_marks(text)
    if is_not_found_only(answer, keep_partial):
        return GenerationResult(
            status=Status.INSUFFICIENT_EVIDENCE,
            llm_calls=calls,
            error_stage="not_found_answer",
            trace=gc_trace,
        )
    idx = parse_citations(text, len(chunks))
    if not idx or not answer:
        return GenerationResult(
            status=Status.GENERATION_ERROR,
            llm_calls=calls,
            trace=gc_trace,
            error_stage="citation",
            error_message="유효한 근거 번호가 없는 답변",
        )
    return GenerationResult(
        status=Status.ANSWERED,
        answer=answer,
        citations=[chunks[i].chunk_id for i in idx],
        llm_calls=calls,
        trace=gc_trace,
    )
