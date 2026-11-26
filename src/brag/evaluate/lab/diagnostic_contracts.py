"""Versioned Lab-only diagnostics. Metadata pointers, not question/answer bodies."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .contracts import Grade, Outcome
from .paths import validate_run_id

DIAGNOSTIC_POLICY_VERSION = "diagnostic-1"


class DiagnosticStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    SUSPECTED = "SUSPECTED"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class Stage(StrEnum):
    GOLD = "gold"
    SOURCE = "source"
    CHUNK = "chunk"
    RETRIEVAL = "retrieval"
    RERANK = "rerank"
    CONTEXT = "context"
    GENERATION = "generation"
    CITATION = "citation"
    FORMAT = "format"
    EXECUTION = "execution"
    USAGE = "usage"
    DIAGNOSIS = "diagnosis"


class Cause(StrEnum):
    GOLD_ANSWER_ERROR = "GOLD_ANSWER_ERROR"
    GOLD_PAGE_ERROR = "GOLD_PAGE_ERROR"
    GOLD_MODEL_SCOPE_ERROR = "GOLD_MODEL_SCOPE_ERROR"
    QUESTION_AMBIGUOUS = "QUESTION_AMBIGUOUS"
    CRITERIA_UNCLEAR = "CRITERIA_UNCLEAR"
    ANSWERABILITY_ERROR = "ANSWERABILITY_ERROR"
    SOURCE_MISSING = "SOURCE_MISSING"
    PDF_EXTRACTION_ERROR = "PDF_EXTRACTION_ERROR"
    TABLE_STRUCTURE_LOSS = "TABLE_STRUCTURE_LOSS"
    FOOTNOTE_SPLIT = "FOOTNOTE_SPLIT"
    CHUNK_BOUNDARY_LOSS = "CHUNK_BOUNDARY_LOSS"
    HIERARCHY_LOSS = "HIERARCHY_LOSS"
    MODEL_METADATA_ERROR = "MODEL_METADATA_ERROR"
    RETRIEVAL_MISS = "RETRIEVAL_MISS"
    RANKING_LOSS = "RANKING_LOSS"
    RETRIEVAL_MODEL_CONFUSION = "RETRIEVAL_MODEL_CONFUSION"
    MODEL_FILTER_ERROR = "MODEL_FILTER_ERROR"
    MULTI_EVIDENCE_MISSING = "MULTI_EVIDENCE_MISSING"
    CONTEXT_LOSS = "CONTEXT_LOSS"
    INTERPRETATION_ERROR = "INTERPRETATION_ERROR"
    GENERATION_MODEL_CONFUSION = "GENERATION_MODEL_CONFUSION"
    NUMERIC_UNIT_ERROR = "NUMERIC_UNIT_ERROR"
    CONDITION_IGNORED = "CONDITION_IGNORED"
    STEP_ORDER_ERROR = "STEP_ORDER_ERROR"
    FACT_OMISSION = "FACT_OMISSION"
    UNSUPPORTED_CLAIM = "UNSUPPORTED_CLAIM"
    CITATION_MISMATCH = "CITATION_MISMATCH"
    FORMAT_VIOLATION = "FORMAT_VIOLATION"
    FALSE_REFUSAL = "FALSE_REFUSAL"
    UNANSWERABLE_ANSWER = "UNANSWERABLE_ANSWER"
    CORRECT_REFUSAL = "CORRECT_REFUSAL"
    REFUSAL_UNDETERMINED = "REFUSAL_UNDETERMINED"
    TIMEOUT = "TIMEOUT"
    API_ERROR = "API_ERROR"
    EXECUTION_ERROR = "EXECUTION_ERROR"
    MISSING_RESPONSE = "MISSING_RESPONSE"
    RESPONSE_PARSE_ERROR = "RESPONSE_PARSE_ERROR"
    INTERRUPTED = "INTERRUPTED"
    USAGE_MISSING = "USAGE_MISSING"
    EVIDENCE_MISSING = "EVIDENCE_MISSING"
    CAUSE_UNRESOLVED = "CAUSE_UNRESOLVED"
    GOLD_PENDING = "GOLD_PENDING"
    CORRECT = "CORRECT"
    NOT_RUN = "NOT_RUN"


@dataclass(frozen=True)
class CausePolicy:
    stage: Stage
    owner: str
    action: str
    is_error: bool = True


# Owner is a suggested review area, never attribution of personal responsibility.
POLICIES = {
    **{
        c: CausePolicy(Stage.GOLD, "A", "원문·모델·개별 사실·AND/OR·채점 기준을 재검수한다.")
        for c in (
            Cause.GOLD_ANSWER_ERROR,
            Cause.GOLD_PAGE_ERROR,
            Cause.GOLD_MODEL_SCOPE_ERROR,
            Cause.QUESTION_AMBIGUOUS,
            Cause.CRITERIA_UNCLEAR,
            Cause.ANSWERABILITY_ERROR,
        )
    },
    Cause.SOURCE_MISSING: CausePolicy(
        Stage.SOURCE, "A", "공식 원본·manifest 및 문서 존재 증빙을 확인한다."
    ),
    Cause.PDF_EXTRACTION_ERROR: CausePolicy(
        Stage.SOURCE, "A", "원본과 추출 결과를 해당 페이지에서 대조한다."
    ),
    **{
        c: CausePolicy(
            Stage.CHUNK, "A/B", "A의 ingest 구조 보존과 B의 검색 소비 방식을 함께 검토한다."
        )
        for c in (
            Cause.TABLE_STRUCTURE_LOSS,
            Cause.FOOTNOTE_SPLIT,
            Cause.CHUNK_BOUNDARY_LOSS,
            Cause.HIERARCHY_LOSS,
            Cause.MODEL_METADATA_ERROR,
        )
    },
    **{
        c: CausePolicy(
            Stage.RETRIEVAL,
            "B",
            "고정된 검색 후보·순위·모델 필터 및 fact별 근거 커버리지를 대조한다.",
        )
        for c in (
            Cause.RETRIEVAL_MISS,
            Cause.RANKING_LOSS,
            Cause.RETRIEVAL_MODEL_CONFUSION,
            Cause.MODEL_FILTER_ERROR,
            Cause.MULTI_EVIDENCE_MISSING,
        )
    },
    Cause.CONTEXT_LOSS: CausePolicy(
        Stage.CONTEXT, "B/C", "실제 선택 근거와 실제 전달 컨텍스트의 차이 및 길이 제한을 확인한다."
    ),
    **{
        c: CausePolicy(
            Stage.GENERATION,
            "C",
            "실제 전달된 fact 근거와 답변의 모델·값·단위·조건·순서를 대조한다.",
        )
        for c in (
            Cause.INTERPRETATION_ERROR,
            Cause.GENERATION_MODEL_CONFUSION,
            Cause.NUMERIC_UNIT_ERROR,
            Cause.CONDITION_IGNORED,
            Cause.STEP_ORDER_ERROR,
            Cause.FACT_OMISSION,
            Cause.UNSUPPORTED_CLAIM,
        )
    },
    Cause.CITATION_MISMATCH: CausePolicy(
        Stage.CITATION, "C", "인용의 실제 fact 지원 여부와 Strict Gold 대체 근거를 구분해 검수한다."
    ),
    Cause.FORMAT_VIOLATION: CausePolicy(
        Stage.FORMAT, "C", "기존 출력 형식 검증기와 생성 지시를 대조한다."
    ),
    Cause.FALSE_REFUSAL: CausePolicy(
        Stage.GENERATION, "B/C", "답변 가능 Gold와 실제 전달 근거 및 거부 원인을 검토한다."
    ),
    Cause.UNANSWERABLE_ANSWER: CausePolicy(
        Stage.GENERATION, "C", "확정된 답변 불가 범위와 응답 상태·주장 지원 여부를 대조한다."
    ),
    **{
        c: CausePolicy(
            Stage.EXECUTION, "C", "요청·시도·오류·중단 기록을 보존하고 실행 단계 원인을 확인한다."
        )
        for c in (
            Cause.TIMEOUT,
            Cause.API_ERROR,
            Cause.MISSING_RESPONSE,
            Cause.RESPONSE_PARSE_ERROR,
            Cause.INTERRUPTED,
            Cause.EXECUTION_ERROR,
        )
    },
    Cause.USAGE_MISSING: CausePolicy(
        Stage.USAGE, "C", "누락 usage를 0으로 보정하지 말고 원본 사용량 기록을 확인한다."
    ),
    **{
        c: CausePolicy(
            Stage.DIAGNOSIS,
            "REVIEW_REQUIRED",
            "필요한 단계 증빙 또는 사람 검수 결과를 추가한다.",
            False,
        )
        for c in (
            Cause.CORRECT,
            Cause.CORRECT_REFUSAL,
            Cause.REFUSAL_UNDETERMINED,
            Cause.EVIDENCE_MISSING,
            Cause.CAUSE_UNRESOLVED,
            Cause.GOLD_PENDING,
            Cause.NOT_RUN,
        )
    },
}
GOLD_ERRORS = frozenset(c for c, p in POLICIES.items() if p.stage == Stage.GOLD)


DERIVED_CAUSES = frozenset(
    {
        Cause.RETRIEVAL_MISS,
        Cause.RANKING_LOSS,
        Cause.MULTI_EVIDENCE_MISSING,
        Cause.CONTEXT_LOSS,
        Cause.FALSE_REFUSAL,
        Cause.UNANSWERABLE_ANSWER,
        Cause.TIMEOUT,
        Cause.API_ERROR,
        Cause.EXECUTION_ERROR,
        Cause.MISSING_RESPONSE,
        Cause.RESPONSE_PARSE_ERROR,
        Cause.INTERRUPTED,
        Cause.USAGE_MISSING,
    }
)


class Execution(StrEnum):
    SUCCESS = "success"
    TIMEOUT = "timeout"
    API_ERROR = "api_error"
    MISSING = "missing_response"
    PARSE_ERROR = "parse_error"
    INTERRUPTED = "interrupted"
    NOT_RUN = "not_run"
    UNKNOWN = "unknown"


def _text(value):
    from .materials import _secret

    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 512
        or any(ch in value for ch in "\r\n\x00")
        or _secret(value)
    ):
        raise ValueError("invalid_diagnostic_identifier")


@dataclass(frozen=True)
class EvidencePointer:
    evidence_id: str
    stage: Stage
    source_ref: str
    method: str  # metadata/source-review/synthetic-check; no body text


@dataclass(frozen=True)
class FactRequirement:
    fact_id: str
    support_options: tuple[tuple[str, ...], ...]  # OR options; AND references in an option


@dataclass(frozen=True)
class FactSupport:
    fact_id: str
    supported: bool | None
    supporting_options: tuple[tuple[str, ...], ...] = ()
    evidence_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageTrace:
    stage: Stage
    complete: bool
    references: tuple[str, ...]
    facts: tuple[FactSupport, ...]
    evidence_ids: tuple[str, ...]
    selected_references: tuple[str, ...] | None = None
    cutoff: int | None = None


@dataclass(frozen=True)
class ReviewCheck:
    cause: Cause
    verdict: str  # FAIL/PASS/UNKNOWN, adjudicated observation, not an inferred cause
    evidence_ids: tuple[str, ...]
    status: DiagnosticStatus = DiagnosticStatus.CONFIRMED


@dataclass(frozen=True)
class DiagnosticInput:
    run_id: str
    qid: str
    round_index: int
    origin: str  # synthetic_fixture / approved_non_hidden; hidden inputs not supported
    gold_verified: bool
    answerable: bool | None
    requirements: tuple[FactRequirement, ...]
    execution: Execution
    refused: bool | None = None
    grade: Grade | None = None
    evidence: tuple[EvidencePointer, ...] = ()
    grade_evidence_ids: tuple[str, ...] = ()
    response_evidence_ids: tuple[str, ...] = ()
    gold_evidence_ids: tuple[str, ...] = ()
    traces: tuple[StageTrace, ...] = ()
    checks: tuple[ReviewCheck, ...] = ()
    execution_evidence_ids: tuple[str, ...] = ()
    citations: tuple[str, ...] | None = None
    citation_evidence_ids: tuple[str, ...] = ()
    usage_complete: bool | None = None
    usage_evidence_ids: tuple[str, ...] = ()

    def validate(self):
        validate_run_id(self.run_id)
        _text(self.qid)
        if type(self.round_index) is not int or self.round_index < 0:
            raise ValueError("invalid_round")
        if self.origin not in {"synthetic_fixture", "approved_non_hidden"}:
            raise ValueError("hidden_or_unknown_origin")
        if type(self.gold_verified) is not bool or (
            self.answerable is not None and type(self.answerable) is not bool
        ):
            raise ValueError("invalid_gold_status")
        if not isinstance(self.execution, Execution):
            raise ValueError("invalid_execution")
        for seq in (
            self.requirements,
            self.evidence,
            self.traces,
            self.checks,
            self.grade_evidence_ids,
            self.response_evidence_ids,
            self.gold_evidence_ids,
            self.usage_evidence_ids,
            self.execution_evidence_ids,
            self.citation_evidence_ids,
        ):
            if not isinstance(seq, tuple):
                raise ValueError("immutable_diagnostic_input_required")
        if self.refused is not None and type(self.refused) is not bool:
            raise ValueError("invalid_refusal")
        if self.usage_complete is not None and type(self.usage_complete) is not bool:
            raise ValueError("invalid_usage")
        if self.execution == Execution.SUCCESS:
            if self.refused is None or not self.response_evidence_ids:
                raise ValueError("successful_response_observation_required")
        elif self.refused is not None:
            raise ValueError("response_execution_conflict")
        if self.gold_verified and (self.answerable is None or not self.gold_evidence_ids):
            raise ValueError("gold_review_evidence_required")
        if self.gold_verified and self.answerable is True and not self.requirements:
            raise ValueError("missing_fact_requirements")
        if self.citations is not None:
            if (
                not isinstance(self.citations, tuple)
                or len(set(self.citations)) != len(self.citations)
                or not self.citation_evidence_ids
                or self.execution != Execution.SUCCESS
            ):
                raise ValueError("invalid_citation_observation")
            for ref in self.citations:
                _text(ref)
        if self.usage_complete is False and not self.usage_evidence_ids:
            raise ValueError("usage_observation_required")
        if (
            self.execution not in {Execution.SUCCESS, Execution.UNKNOWN}
            and not self.execution_evidence_ids
        ):
            raise ValueError("execution_observation_required")
        ids = {}
        for e in self.evidence:
            if not isinstance(e, EvidencePointer) or not isinstance(e.stage, Stage):
                raise ValueError("invalid_evidence_pointer")
            for value in (e.evidence_id, e.source_ref, e.method):
                _text(value)
            if e.evidence_id in ids:
                raise ValueError("duplicate_evidence")
            ids[e.evidence_id] = e

        def pointers(values, stage=None):
            if not isinstance(values, tuple) or len(set(values)) != len(values):
                raise ValueError("invalid_evidence_list")
            if any(v not in ids or (stage is not None and ids[v].stage != stage) for v in values):
                raise ValueError("unresolved_evidence_pointer")

        for values, stage in (
            (self.gold_evidence_ids, Stage.GOLD),
            (self.grade_evidence_ids, None),
            (self.response_evidence_ids, Stage.GENERATION),
            (self.usage_evidence_ids, Stage.USAGE),
            (self.execution_evidence_ids, Stage.EXECUTION),
            (self.citation_evidence_ids, Stage.CITATION),
        ):
            pointers(values, stage)
        fact_ids = set()
        for f in self.requirements:
            _text(f.fact_id)
            if f.fact_id in fact_ids or not isinstance(f.support_options, tuple):
                raise ValueError("duplicate_or_missing_fact")
            fact_ids.add(f.fact_id)
            for option in f.support_options:
                if not isinstance(option, tuple) or not option or len(set(option)) != len(option):
                    raise ValueError("invalid_evidence_and_or")
                for ref in option:
                    _text(ref)
        seen_stages = set()
        for t in self.traces:
            if (
                not isinstance(t, StageTrace)
                or not isinstance(t.stage, Stage)
                or t.stage
                not in {Stage.SOURCE, Stage.CHUNK, Stage.RETRIEVAL, Stage.RERANK, Stage.CONTEXT}
                or t.stage in seen_stages
                or type(t.complete) is not bool
            ):
                raise ValueError("invalid_or_duplicate_trace")
            seen_stages.add(t.stage)
            if not isinstance(t.references, tuple) or len(set(t.references)) != len(t.references):
                raise ValueError("invalid_trace_references")
            for ref in t.references:
                _text(ref)
            pointers(t.evidence_ids, t.stage)
            if not t.evidence_ids or not isinstance(t.facts, tuple):
                raise ValueError("trace_observation_required")
            if t.selected_references is not None:
                if (
                    t.stage not in {Stage.RETRIEVAL, Stage.RERANK}
                    or not isinstance(t.selected_references, tuple)
                    or len(set(t.selected_references)) != len(t.selected_references)
                    or not set(t.selected_references) <= set(t.references)
                ):
                    raise ValueError("invalid_selected_references")
            if t.cutoff is not None and (
                t.stage not in {Stage.RETRIEVAL, Stage.RERANK}
                or type(t.cutoff) is not int
                or not 1 <= t.cutoff <= len(t.references)
            ):
                raise ValueError("invalid_cutoff")
            seen_facts = set()
            for support in t.facts:
                if support.fact_id not in fact_ids or support.fact_id in seen_facts:
                    raise ValueError("invalid_trace_fact")
                seen_facts.add(support.fact_id)
                if support.supported is not None and type(support.supported) is not bool:
                    raise ValueError("invalid_fact_support")
                pointers(support.evidence_ids, t.stage)
                if support.supported is not None and not support.evidence_ids:
                    raise ValueError("fact_review_evidence_required")
                if not isinstance(support.supporting_options, tuple):
                    raise ValueError("invalid_support_options")
                if support.supported is True and not support.supporting_options:
                    raise ValueError("positive_fact_proof_required")
                if support.supported is not True and support.supporting_options:
                    raise ValueError("unsupported_fact_has_proof")
                for option in support.supporting_options:
                    if (
                        not isinstance(option, tuple)
                        or not option
                        or len(set(option)) != len(option)
                        or not set(option) <= set(t.references)
                    ):
                        raise ValueError("fact_proof_not_in_trace")
        seen_checks = set()
        for check in self.checks:
            if (
                not isinstance(check.cause, Cause)
                or check.cause in DERIVED_CAUSES
                or check.cause in seen_checks
                or not POLICIES[check.cause].is_error
                or check.verdict not in {"PASS", "FAIL", "UNKNOWN"}
                or not isinstance(check.status, DiagnosticStatus)
                or check.status
                not in {
                    DiagnosticStatus.CONFIRMED,
                    DiagnosticStatus.SUSPECTED,
                    DiagnosticStatus.REVIEW_REQUIRED,
                }
            ):
                raise ValueError("invalid_review_check")
            seen_checks.add(check.cause)
            pointers(check.evidence_ids)
            if check.evidence_ids and not any(
                ids[e].stage == POLICIES[check.cause].stage for e in check.evidence_ids
            ):
                raise ValueError("review_check_stage_binding")
            if check.verdict != "UNKNOWN" and not check.evidence_ids:
                raise ValueError("review_check_evidence_required")
        if self.grade is not None:
            g = self.grade
            if (
                not isinstance(g, Grade)
                or g.qid != self.qid
                or g.round_index != self.round_index
                or not isinstance(g.outcome, Outcome)
                or not self.grade_evidence_ids
            ):
                raise ValueError("grade_binding")
            if any(type(v) is not int or v < 0 for v in (g.facts_covered, g.facts_total)):
                raise ValueError("invalid_fact_counts")
            if g.facts_covered > g.facts_total or g.facts_total != len(self.requirements):
                raise ValueError("grade_fact_count_mismatch")
            if any(v is not None and type(v) is not bool for v in (g.value_match, g.evidence_ok)):
                raise ValueError("invalid_grade_flags")
            if g.behavior not in {"answered", "refused", "none"}:
                raise ValueError("invalid_grade_behavior")
            if self.execution == Execution.SUCCESS and (
                g.outcome in {Outcome.ERROR, Outcome.TIMEOUT}
                or g.behavior != ("refused" if self.refused else "answered")
            ):
                raise ValueError("grade_response_conflict")
            if self.execution == Execution.NOT_RUN:
                raise ValueError("unexecuted_item_has_grade")


@dataclass(frozen=True)
class Finding:
    category: Cause
    diagnostic_status: DiagnosticStatus
    confidence_level: str
    supporting_evidence: tuple[str, ...]
    missing_evidence: tuple[str, ...]
    affected_pipeline_stage: Stage
    recommended_action: str
    suggested_owner: str
    is_error: bool
    basis: str


@dataclass(frozen=True)
class Diagnosis:
    run_id: str
    qid: str
    round_index: int
    grade_status: str
    answer_status: str
    error_categories: tuple[Cause, ...]
    primary_error: Cause | None
    contributing_errors: tuple[Cause, ...]
    diagnostic_status: DiagnosticStatus
    confidence_level: str
    supporting_evidence: tuple[str, ...]
    missing_evidence: tuple[str, ...]
    affected_pipeline_stage: tuple[Stage, ...]
    recommended_action: tuple[str, ...]
    suggested_owner: tuple[str, ...]
    review_required: bool
    findings: tuple[Finding, ...]
    diagnostic_policy_version: str = DIAGNOSTIC_POLICY_VERSION
