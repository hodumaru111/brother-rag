"""Plan-only reevaluation contracts; no exam freeze, Adapter call or paid execution."""

from __future__ import annotations

from .bank_filters import filter_bank
from .exam_freeze import FreezeError, block_real_freeze
from .exam_profiles import preview_profile
from .improvement import MODES
from .trace_analysis import compare_bundles


def comparison_readiness(
    left=None, right=None, *, axis=None, ks=(), round_left=None, round_right=None
):
    if left is None or right is None:
        return {
            "status": "AFTER_DATA_UNAVAILABLE",
            "effect_status": "NOT_VALIDATED",
            "required": [
                "compatible_before_after_records",
                "declared_change_axis",
                "exam_gold_corpus_config_versions",
            ],
        }
    result = compare_bundles(left, right, axis, ks, round_left, round_right)
    return {
        "status": result["status"],
        "reasons": result["reasons"],
        "paired_items": result["paired_items"],
        "axis": axis,
        "effect_status": "NOT_VALIDATED",
    }


def _profile(item):
    code = item["error_category"]
    stages = set(item["affected_pipeline_stages"])
    if code == "STEP_ORDER_ERROR":
        return "workflow"
    if stages & {"execution", "usage"}:
        return "integration"
    if stages & {"source", "chunk"}:
        return "structure"
    if stages & {"retrieval", "rerank", "context"}:
        return "scale"
    if stages & {"gold", "generation", "citation", "format"}:
        return "baseline"
    return "custom"


def reevaluation_plans(
    report,
    registry,
    *,
    candidates=(),
    corpus=None,
    source_records=(),
    questions=None,
    comparison=None,
):
    plans = []
    comparison = comparison or comparison_readiness()
    policy = report["policy"]
    for item in report["items"]:
        profile = registry.select(_profile(item), question_count=questions)
        # Existing profile counts and allocation contract remain authoritative.
        filtered = filter_bank(
            candidates, domains=tuple(item["content_domains"]), models=tuple(item["models"])
        )
        preview = preview_profile(
            registry, profile, corpus=corpus, candidates=filtered, source_records=source_records
        )
        try:
            block_real_freeze(preview)
        except FreezeError as exc:
            gate = str(exc)
        else:
            raise ValueError("unexpected_real_freeze_permission")
        approved = preview["allocation"]["approved"]
        held = tuple(
            c
            for c in filtered
            if c.sidecar.provenance.exposure == "held_out"
            and c.sidecar.provenance.parent_reference is None
            and c.question.qid not in {q["qid"] for q in item["case_references"]}
        )
        held_preview = preview_profile(
            registry, profile, corpus=corpus, candidates=held, source_records=source_records
        )
        stages = set(item["affected_pipeline_stages"])
        axis = (
            "rerank"
            if "rerank" in stages
            else "retrieval"
            if "retrieval" in stages
            else "chunking"
            if stages & {"source", "chunk"}
            else "generation"
            if stages & {"generation", "citation", "format"}
            else None
        )
        modes = []
        for mode in MODES:
            amount = held_preview["allocation"]["approved"] if mode == "New/Held-out" else approved
            blocked = [
                "PLAN_ONLY_NO_EXECUTION",
                "TEAM_GOLD_REVIEW_REQUIRED",
                "FROZEN_EXAM_GATE:" + gate,
                "EXPLICIT_RUN_AND_COST_APPROVAL_REQUIRED_FOR_FUTURE_PAID_WORK",
            ]
            if amount < profile.question_count:
                blocked.append("APPROVED_CANDIDATE_SHORTFALL")
            if mode == "Weakness":
                blocked.append("WEAKNESS_EXECUTION_MODE_NOT_IMPLEMENTED")
            if mode == "Regression":
                blocked.extend(
                    (
                        "EXPOSED_REGRESSION_NOT_GENERALIZATION",
                        "REGRESSION_EXECUTION_MODE_NOT_IMPLEMENTED",
                    )
                )
            if mode == "New/Held-out":
                blocked.append("INDEPENDENCE_AND_FACT_FAMILY_REVIEW_REQUIRED")
            if mode == "A/B" and comparison["status"] != "COMPATIBLE_DECLARED_METADATA":
                blocked.append("COMPARISON_NOT_READY")
            if mode == "Repeat":
                blocked.append("INDEPENDENT_REPEAT_EXECUTION_REQUIRES_LATER_IMPLEMENTATION")
            modes.append(
                {
                    "mode": mode,
                    "purpose": {
                        "Regression": "기존 자체 문항의 오류 해소 검증(튜닝 노출 있음)",
                        "Weakness": "취약 유형의 새 승인 문항으로 원인별 검증",
                        "New/Held-out": "개선/튜닝 노출과 독립된 새 문항으로 일반화 확인",
                        "A/B": "동일 시험지·Gold·정책에서 선언한 변수만 변경해 비교",
                        "Repeat": "동일 설정·시험지로 독립 반복하여 재현성 검토",
                    }[mode],
                    "requested_questions": profile.question_count,
                    "approved_available": amount,
                    "approved_shortfall": max(0, profile.question_count - amount),
                    "repeat_count": policy["repeat_count"] if mode == "Repeat" else None,
                    "comparison_axis": "repeat"
                    if mode == "Repeat"
                    else axis
                    if mode == "A/B"
                    else None,
                    "execution_ready": False,
                    "freeze_performed": False,
                    "run_executed": False,
                    "blocked_by": blocked,
                }
            )
        requests = [r["required_material"] for r in item["evidence_requests"]]
        plans.append(
            {
                "improvement_id": item["improvement_id"],
                "error_category": item["error_category"],
                "objective": item["recommended_action"],
                "models": item["models"],
                "categories": item["categories"],
                "content_domains": item["content_domains"],
                "difficulties": item["difficulties"],
                "profile_id": profile.profile_id,
                "profile_fingerprint": profile.fingerprint,
                "profile_is_internal_strategy_not_official_day_topic": True,
                "existing_case_references": item["case_references"],
                "allocation_preview": preview["allocation"],
                "required_evidence": requests,
                "control_identity": item["scope_identity"],
                "comparison_readiness": comparison,
                "metrics": [
                    "confirmed_error_items_and_denominator",
                    "required_fact_AND_OR_support",
                    "citation_fact_support",
                    "format_compliance",
                    "normal_and_false_refusal",
                    "regression_cases",
                    "STEP2_retrieval_metrics_when_observed",
                ],
                "success_criteria": [
                    "해당 원인이 새 증빙에서 해소됐는지 검수",
                    "기존 정상 답변·정상 거부·복합 사실·근거·형식의 신규 회귀를 확인",
                    "동일 문항 회귀 결과와 독립 held-out 일반화 결과를 분리",
                    "미확정 Gold/증빙 없음은 성공으로 집계하지 않음",
                    "작은 표본·단일 반복으로 실제 운영 개선 효과를 확정하지 않음",
                ],
                "modes": modes,
                "effect_status": "NOT_VALIDATED",
                "additional_evidence_requests": [
                    {
                        "improvement_id": item["improvement_id"],
                        "status": "COMPARISON_INCOMPATIBLE"
                        if comparison["status"] == "INCOMPATIBLE"
                        else "CONFIG_VERSION_REQUIRED",
                        "suggested_owner": "A/B/C",
                        "required_material": "?? ???/Gold/??? ?? ??? ?? ?? ?? ? ??? ??",
                    }
                ]
                if comparison["status"] != "COMPATIBLE_DECLARED_METADATA"
                else [],
                "evaluation_executed": False,
            }
        )
    return {
        "format": "lab-reevaluation-plan-1",
        "plans": plans,
        "evaluation_executed": False,
        "real_gold_approved_by_planner": 0,
        "paid_calls": 0,
    }
