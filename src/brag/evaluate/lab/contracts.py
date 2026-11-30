"""Evaluation Lab 내부 계약 (Phase 1).

공용 스키마(`brag.schemas`)는 건드리지 않는다. 합성 시험지 전용 경량 계약이며,
실제 RAG 어댑터(Phase 4)는 `EvalItem`/`PipelineResult`/`RunRecord`/`Grade` 로 변환하는
얇은 어댑터에서 이 계약과 연결한다.

데이터 누출 방지: 평가 대상(Adapter)에는 `PublicQuestion` 만 전달한다.
정답(`GoldItem`)은 채점 모듈과 저장소만 접근한다.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

LAB_VERSION = "0.3.0-phase1-final-fixes"
ADAPTER_INPUT_VERSION = "adapter-input-2"  # v2: category·difficulty 제거(NF-1)
EXAM_GENERATOR_VERSION = "synthetic-2"  # v2: 출처 표기를 정답 근거와 분리(passage 단위 id)
GRADER_VERSION = "grader-2"  # v2: 근거 집합 일치, 부정 표현은 검수 필요
SCHEMA_VERSION = 2


class Difficulty(StrEnum):
    LOW = "하"
    MID = "중"
    HIGH = "상"
    MIXED = "혼합"


CONCRETE_DIFFICULTIES = (Difficulty.LOW, Difficulty.MID, Difficulty.HIGH)


class Mode(StrEnum):
    QUICK = "quick"
    STANDARD = "standard"
    FULL = "full"
    CUSTOM = "custom"
    REGRESSION = "regression"
    WEAKNESS = "weakness"


SUPPORTED_MODES = (Mode.QUICK, Mode.STANDARD, Mode.FULL, Mode.CUSTOM)
MODE_QUESTIONS = {Mode.QUICK: 30, Mode.STANDARD: 50, Mode.FULL: 100}


class Outcome(StrEnum):
    CORRECT = "CORRECT"
    PARTIAL = "PARTIAL"
    WRONG = "WRONG"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    ERROR = "ERROR"
    TIMEOUT = "TIMEOUT"


class ErrorType(StrEnum):
    """Phase 1 에서 검증 가능한 Mock 오류 유형(관측값). 원인 추정이 아니다."""

    WRONG_ANSWER = "wrong_answer"
    PARTIAL_ANSWER = "partial_answer"
    FALSE_REFUSAL = "false_refusal"
    UNSUPPORTED_ANSWER = "unsupported_answer"
    EVIDENCE_MISMATCH = "evidence_mismatch"
    REVIEW_REQUIRED = "review_required"
    EXECUTION_ERROR = "execution_error"
    TIMEOUT = "timeout"
    MISSING_RESPONSE = "missing_response"


class ItemState(StrEnum):
    """문항 처리 상태. 미실행(NOT_RUN)은 오답이 아니다."""

    NOT_RUN = "not_run"
    GRADED = "graded"  # CORRECT/PARTIAL/WRONG
    REVIEW = "review_required"
    ERROR = "error"
    TIMEOUT = "timeout"


# 자체 분류(공식 평가 유형·출제 비율이 아니다)
CATEGORIES = (
    "single_spec",
    "model_compare",
    "usage_setup",
    "table_footnote_exception",
    "troubleshooting",
    "multi_evidence",
    "qsg",
    "no_evidence",
)

# Brother 공식 Category 와의 후속 연결용 매핑 힌트. 스키마는 바꾸지 않고, 1:1 고정도 하지 않는다.
BROTHER_CATEGORY_HINTS: dict[str, tuple[str, ...]] = {
    "single_spec": ("spec",),
    "model_compare": ("compare",),
    "usage_setup": ("howto",),
    "table_footnote_exception": ("spec", "howto"),
    "troubleshooting": ("troubleshoot",),
    "multi_evidence": ("multi",),
    "qsg": ("howto", "spec", "multi"),  # 질문 목적에 따라 달라짐: 고정하지 않는다
    "no_evidence": ("no_evidence",),
}


@dataclass(frozen=True, slots=True)
class PublicQuestion:
    """평가 대상(Adapter)에게 전달되는 **유일한** 입력 (adapter-input-2).

    포함: 요청 추적용 식별자(qid: 유형을 담지 않는 순번), 질문 본문(문제 풀이에 필요한 공개 자료 포함), 회차 번호.
    제외(시험지 관리·채점·분석용으로만 보관): category, difficulty, answerable, 기대 정답, key_facts,
    gold_evidence, 채점 기준·결과, 이전 회차 응답·오류 기록.
    이것은 함수 인자 수준의 분리이며 프로세스 수준 데이터 격리가 아니다.
    """

    qid: str
    question: str
    round_index: int


@dataclass(frozen=True)
class ExamItem:
    qid: str
    question: str
    category: str
    difficulty: str
    norm_hash: str  # 정규화한 질문의 SHA-256


@dataclass(frozen=True)
class GoldItem:
    qid: str
    answerable: bool
    expected_value: str | None
    key_facts: tuple[str, ...]
    gold_evidence: tuple[str, ...]  # "문서#p쪽" 형식의 합성 근거


@dataclass
class AdapterResponse:
    """평가 대상의 응답. 비용·토큰은 '실제'와 '합성(추정)'을 분리한다."""

    answer: str = ""
    refused: bool = False
    citations: list[str] = field(default_factory=list)
    real_api_calls: int = 0
    real_input_tokens: int = 0
    real_output_tokens: int = 0
    synthetic_tokens: int = 0  # Mock 추정값: 실제 사용량이 아니다
    latency_ms: float = 0.0


class AdapterError(Exception):
    """일시적 오류(재시도 가능)."""


class AdapterPermanentError(Exception):
    """영구 오류(재시도 불필요)."""


class AdapterTimeout(Exception):
    """시간 초과."""


class Adapter(Protocol):
    name: str
    version: str
    is_mock: bool

    def answer(self, q: PublicQuestion, attempt: int) -> AdapterResponse: ...


@dataclass(frozen=True)
class Grade:
    qid: str
    round_index: int
    outcome: Outcome
    error_type: ErrorType | None
    behavior: str  # answered | refused | none
    value_match: bool | None
    facts_covered: int
    facts_total: int
    evidence_ok: bool | None
    note: str


class ResponseContractError(Exception):
    """Adapter 응답이 계약을 위반함. 값 자체는 오류 메시지에 싣지 않는다(비밀 노출 방지)."""


def _plain_int(x: object) -> bool:
    return type(x) is int and x >= 0


def validate_response(resp: object, is_mock: bool) -> AdapterResponse:
    """채점 전 계약 검증. 위반 시 ResponseContractError(고정 코드 메시지)."""
    import math

    if not isinstance(resp, AdapterResponse):
        raise ResponseContractError("response_type")
    if not isinstance(resp.answer, str):
        raise ResponseContractError("answer_type")
    if type(resp.refused) is not bool:
        raise ResponseContractError("refused_type")
    if not isinstance(resp.citations, list) or not all(isinstance(c, str) for c in resp.citations):
        raise ResponseContractError("citations_type")
    for name in (
        "real_api_calls",
        "real_input_tokens",
        "real_output_tokens",
        "synthetic_tokens",
    ):
        if not _plain_int(getattr(resp, name)):
            raise ResponseContractError(f"{name}_value")
    lat = resp.latency_ms
    if type(lat) not in (int, float) or not math.isfinite(lat) or lat < 0:
        raise ResponseContractError("latency_value")
    if is_mock and (resp.real_api_calls or resp.real_input_tokens or resp.real_output_tokens):
        raise ResponseContractError("mock_reported_real_usage")  # 실제·Mock 사용량 혼합 금지
    return resp
