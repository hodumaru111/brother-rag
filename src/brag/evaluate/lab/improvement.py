"""Deterministic improvement triage, not an automatic optimizer or score forecast."""

from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from brag.models import TARGET_MODELS

from .contracts import CATEGORIES
from .diagnostic_contracts import DIAGNOSTIC_POLICY_VERSION, POLICIES, Cause, Stage
from .rule_questions import CONTENT_DOMAINS
from .trace_analysis import aggregate_weakness

PRIORITY_VERSION = "improvement-priority-1"
SCOPE_KEYS = ("corpus_version", "index_version", "config_fingerprint", "exam_sha256", "gold_sha256")
PRIORITIES = ("P0", "P1", "P2", "P3", "REVIEW_REQUIRED")
MODES = ("Regression", "Weakness", "New/Held-out", "A/B", "Repeat")
STATUS_VALUES = {
    "CONFIRMED",
    "SUSPECTED",
    "INSUFFICIENT_EVIDENCE",
    "REVIEW_REQUIRED",
    "NOT_APPLICABLE",
}
STAGE_ORDER = {
    "gold": 0,
    "source": 1,
    "chunk": 2,
    "retrieval": 3,
    "rerank": 4,
    "context": 5,
    "generation": 6,
    "citation": 7,
    "format": 8,
    "execution": 0,
    "usage": 0,
    "diagnosis": 9,
}


@dataclass(frozen=True)
class PriorityPolicy:
    min_samples: int
    recurring_affected_items: int
    recurring_error_rate: float
    broad_groups: int
    repeat_count: int
    p0_causes: tuple[str, ...]
    critical_quality_causes: tuple[str, ...]
    policy_version: str = PRIORITY_VERSION

    def validate(self):
        if self.policy_version != PRIORITY_VERSION:
            raise ValueError("priority_policy_version")
        for v in (
            self.min_samples,
            self.recurring_affected_items,
            self.broad_groups,
            self.repeat_count,
        ):
            if type(v) is not int or v < 1:
                raise ValueError("priority_policy_positive_int")
        if self.repeat_count < 2:
            raise ValueError("repeat_plan_needs_multiple_runs")
        if (
            type(self.recurring_error_rate) not in (int, float)
            or not math.isfinite(self.recurring_error_rate)
            or not 0 <= self.recurring_error_rate <= 1
        ):
            raise ValueError("priority_policy_rate")
        for seq in (self.p0_causes, self.critical_quality_causes):
            if not isinstance(seq, tuple) or len(set(seq)) != len(seq):
                raise ValueError("priority_policy_causes")
            for c in seq:
                if not POLICIES[Cause(c)].is_error:
                    raise ValueError("normal_is_not_priority_cause")


def load_priority_policy(path: Path):
    from .paths import _no_links

    _no_links(path)
    if path.suffix.lower() not in {".yaml", ".yml"}:
        raise ValueError("policy_yaml_required")
    obj = yaml.safe_load(path.read_text("utf-8"))
    obj["p0_causes"] = tuple(obj["p0_causes"])
    obj["critical_quality_causes"] = tuple(obj["critical_quality_causes"])
    result = PriorityPolicy(**obj)
    result.validate()
    return result


def _key(row):
    return (row["run_id"], row["round_index"], row["qid"])


def _scope(row):
    identity = row.get("identity") or {}
    values = [row["origin"], row["diagnosis"]["diagnostic_policy_version"]]
    values += [identity.get(k) for k in SCOPE_KEYS]
    # Unknown identities from different runs must never be pooled as if equal.
    if any(v is None for v in values):
        values.append(row["run_id"])
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"))


def _validate_rows(rows):
    from .diagnostic_contracts import _text
    from .paths import validate_run_id

    keys = set()
    for r in rows:
        validate_run_id(r["run_id"])
        _text(r["qid"])
        if type(r["round_index"]) is not int or r["round_index"] < 0:
            raise ValueError("priority_round")
        if r["origin"] not in {"synthetic_fixture", "approved_non_hidden"}:
            raise ValueError("priority_origin")
        if _key(r) in keys:
            raise ValueError("duplicate_priority_input")
        keys.add(_key(r))
        d = r["diagnosis"]
        if (d["run_id"], d["round_index"], d["qid"]) != _key(r):
            raise ValueError("diagnosis_binding")
        if d["diagnostic_policy_version"] != DIAGNOSTIC_POLICY_VERSION:
            raise ValueError("diagnostic_policy_mismatch")
        meta = r.get("metadata") or {}
        if meta.get("category") not in {*CATEGORIES, None}:
            raise ValueError("priority_category")
        if meta.get("difficulty") not in {"하", "중", "상", None}:
            raise ValueError("priority_difficulty")
        if not set(meta.get("models") or []) <= set(TARGET_MODELS):
            raise ValueError("priority_models")
        if not set(meta.get("domains") or []) <= set(CONTENT_DOMAINS):
            raise ValueError("priority_domains")
        seen = set()
        for f in d["findings"]:
            cause = Cause(f["category"])
            if cause in seen:
                raise ValueError("duplicate_finding")
            seen.add(cause)
            Stage(f["affected_pipeline_stage"])
            if f["is_error"] is not POLICIES[cause].is_error:
                raise ValueError("finding_error_flag")
            if f["diagnostic_status"] not in STATUS_VALUES:
                raise ValueError("finding_status")
            if (
                f["is_error"]
                and f["diagnostic_status"] == "CONFIRMED"
                and not f["supporting_evidence"]
            ):
                raise ValueError("confirmed_error_without_evidence")
            for ref in (*f["supporting_evidence"], *f["missing_evidence"]):
                _text(ref)


def _eligible(row, cause):
    matching = [f for f in row["diagnosis"]["findings"] if f["category"] == cause]
    if matching:
        return any(f["diagnostic_status"] == "CONFIRMED" for f in matching)
    if cause in {"FALSE_REFUSAL", "UNANSWERABLE_ANSWER"}:
        if any(f["category"] == "GOLD_PENDING" for f in row["diagnosis"]["findings"]):
            return False
        expected = cause == "FALSE_REFUSAL"
        response = row.get("response_metadata") or {}
        return row.get("answerable") is expected and type(response.get("abstained")) is bool
    stage = POLICIES[Cause(cause)].stage.value
    if stage in {"execution", "usage"}:
        response = row.get("response_metadata") or {}
        if stage == "usage":
            return response.get("usage") is not None
        return response.get("execution_status") not in {None, "unknown", "not_run"}
    if row.get("answerable") is False:
        return False
    cover_stage = {"generation": "response", "format": "response", "gold": "source"}.get(
        stage, stage
    )
    coverage = (row.get("coverage") or {}).get(cover_stage) or {}
    return coverage.get("rate") is not None


def _labels(rows, name):
    values = set()
    for row in rows:
        raw = (row.get("metadata") or {}).get(name)
        values.update(raw if isinstance(raw, list) else (raw,) if raw is not None else ())
    return sorted(values)


def _requests(item):
    requests = {}
    for reason in item["missing_evidence"]:
        lowered = reason.lower()
        if "gold" in lowered or "answerability" in lowered:
            status, owner, need = (
                "GOLD_REVIEW_REQUIRED",
                "A",
                "검수된 Gold/answerability 및 fact별 필수 AND·허용 OR 승인 기록",
            )
        elif (
            "source" in lowered
            or "chunk" in lowered
            or "semantic" in lowered
            or "fact_support" in lowered
        ) and not any(t in lowered for t in ("retriev", "rerank", "context", "citation")):
            status, owner, need = (
                "SOURCE_REVIEW_REQUIRED",
                "A/B",
                "허용된 원문·물리쪽·모델·단위·조건·각주와 개별 사실 검수",
            )
        elif "rerank" in lowered:
            status, owner, need = (
                "RERANK_TRACE_REQUIRED",
                "B",
                "동일 run/qid/회차의 재정렬 입력·결과 순위 및 실제 선택 기록",
            )
        elif "retriev" in lowered or "selected" in lowered:
            status, owner, need = (
                "RETRIEVAL_TRACE_REQUIRED",
                "B",
                "초기 검색 후보·순위·모델 필터와 실제 선택 목록",
            )
        elif ("context" in lowered or "citation" in lowered) and "policy" not in lowered:
            status, owner, need = (
                "GENERATION_CONTEXT_REQUIRED",
                "B/C",
                "실제 전달 chunk ID/순서·truncation 및 응답/인용 검수 참조",
            )
        elif "policy" in lowered or "criteria" in lowered:
            status, owner, need = (
                "POLICY_REVIEW_REQUIRED",
                "A/C",
                "불명확한 채점/거부/형식 정책의 팀 또는 운영진 확인",
            )
        elif "version" in lowered or "identity" in lowered or "config" in lowered:
            status, owner, need = (
                "CONFIG_VERSION_REQUIRED",
                "A/B/C",
                "시험지/Gold/Corpus/색인/config/component fingerprint와 회차 identity",
            )
        elif "sample" in lowered:
            status, owner, need = (
                "ADDITIONAL_SAMPLE_REQUIRED",
                "A",
                "동일 조건의 승인된 자체 문항·실행 기록; 미노출 독립 문항 별도 확보",
            )
        else:
            status, owner, need = (
                "EVIDENCE_REVIEW_REQUIRED",
                "REVIEW_REQUIRED",
                "진단에 누락된 " + reason + " 증빙",
            )
        key = (status, need)
        requests[key] = {"status": status, "suggested_owner": owner, "required_material": need}
    if item["priority"] == "REVIEW_REQUIRED" and not requests:
        requests["uncertainty"] = {
            "status": "EVIDENCE_REVIEW_REQUIRED",
            "suggested_owner": "REVIEW_REQUIRED",
            "required_material": "원인별 확정 판정에 필요한 독립 검수와 단계 증빙",
        }
    return [
        dict(improvement_id=item["improvement_id"], **v)
        for _, v in sorted(requests.items(), key=lambda p: str(p[0]))
    ]


def prioritize(rows, policy: PriorityPolicy):
    rows = tuple(rows)
    policy.validate()
    _validate_rows(rows)
    # Existing aggregation contract validates duplicate item accounting.
    overview = aggregate_weakness(list(rows))
    scopes = defaultdict(list)
    groups = defaultdict(list)
    for row in rows:
        scope = _scope(row)
        scopes[scope].append(row)
        errors = [f for f in row["diagnosis"]["findings"] if f["is_error"]]
        for f in errors:
            groups[(scope, f["category"])].append((row, f))
        if not errors and row["diagnosis"]["review_required"]:
            code = (
                "GOLD_PENDING"
                if any(f["category"] == "GOLD_PENDING" for f in row["diagnosis"]["findings"])
                else "EVIDENCE_MISSING"
            )
            groups[(scope, code)].append((row, None))
    items = []
    for (scope, code), members in sorted(groups.items()):
        universe = scopes[scope]
        cause = Cause(code)
        cp = POLICIES[cause]
        confirmed = {_key(r) for r, f in members if f and f["diagnostic_status"] == "CONFIRMED"}
        suspected = {_key(r) for r, f in members if f and f["diagnostic_status"] == "SUSPECTED"}
        uncertain = {
            _key(r)
            for r, f in members
            if f is None or f["diagnostic_status"] not in {"CONFIRMED", "SUSPECTED"}
        }
        affected = {_key(r) for r, _ in members}
        denominator = sum(_eligible(r, code) for r in universe) if cp.is_error else 0
        rate = len(confirmed) / denominator if confirmed and denominator else None
        meta_rows = [r for r, _ in members]
        source_identity = universe[0].get("identity") or {}
        identity = {k: source_identity.get(k) for k in SCOPE_KEYS}
        identity["components"] = source_identity.get("components")
        identity["diagnostic_policy_version"] = DIAGNOSTIC_POLICY_VERSION
        eligible_questions = (
            len({r["qid"] for r in universe if _eligible(r, code)}) if cp.is_error else 0
        )
        scope_missing = [k + "_version_or_identity" for k in SCOPE_KEYS if identity.get(k) is None]
        models = _labels(meta_rows, "models")
        categories = _labels(meta_rows, "category")
        domains = _labels(meta_rows, "domains")
        breadth = max(len(models), len(categories), len(domains))
        absent = set(scope_missing)
        for row, f in members:
            absent.update(f["missing_evidence"] if f else row["diagnosis"]["missing_evidence"])
        if code in {
            "GOLD_ANSWER_ERROR",
            "GOLD_PAGE_ERROR",
            "GOLD_MODEL_SCOPE_ERROR",
            "ANSWERABILITY_ERROR",
        }:
            absent.add("approved_gold_review")
        if code == "CRITERIA_UNCLEAR":
            absent.add("criteria_policy_confirmation")
        if code == "CITATION_MISMATCH" and (suspected or uncertain):
            absent.add("citation_alternative_policy_review")
        enough = bool(confirmed) and not uncertain and not suspected
        if not confirmed or not cp.is_error:
            priority, reason = "REVIEW_REQUIRED", "NO_CONFIRMED_ERROR"
        elif code in policy.p0_causes:
            priority, reason = "P0", "CONFIGURED_EXECUTION_OR_DATA_BLOCKER"
        elif scope_missing or eligible_questions < policy.min_samples:
            priority, reason = "REVIEW_REQUIRED", "SCOPE_OR_SAMPLE_REVIEW"
            if eligible_questions < policy.min_samples:
                absent.add("additional_compatible_samples")
        elif (
            len(confirmed) >= policy.recurring_affected_items or rate >= policy.recurring_error_rate
        ) and (breadth >= policy.broad_groups or code in policy.critical_quality_causes):
            priority, reason = "P1", "RECURRENT_OR_BROAD_CONFIRMED_ERROR"
        elif rate is not None and (
            len(confirmed) >= policy.recurring_affected_items
            or code in policy.critical_quality_causes
        ):
            priority, reason = "P2", "CONFIRMED_QUALITY_REVIEW"
        else:
            priority, reason = "P3", "OBSERVED_LIMITED_SCOPE"
        ident = "IMP-" + hashlib.sha256((scope + "|" + code).encode()).hexdigest()[:16]
        evidence = sorted(
            {
                f"{r['run_id']}:r{r['round_index']}:{r['qid']}:{e}"
                for r, f in members
                if f
                for e in f["supporting_evidence"]
            }
        )
        case_refs = [{"run_id": a, "round_index": b, "qid": c} for a, b, c in sorted(affected)]
        stages = sorted({f["affected_pipeline_stage"] for _, f in members if f})
        item = {
            "improvement_id": ident,
            "origin": universe[0]["origin"],
            "scope_identity": identity,
            "diagnostic_policy_version": DIAGNOSTIC_POLICY_VERSION,
            "priority_policy_version": policy.policy_version,
            "error_category": code,
            "affected_pipeline_stages": stages,
            "priority": priority,
            "priority_basis": reason,
            "work_queue": "EVIDENCE_REVIEW"
            if priority == "REVIEW_REQUIRED"
            else "IMPROVEMENT_REVIEW",
            "diagnostic_certainty": "CONFIRMED" if enough else "MIXED_OR_UNCONFIRMED",
            "scope_sample_count": len(universe),
            "related_execution_items": len(affected),
            "distinct_question_count": len({r["qid"] for r, _ in members}),
            "confirmed_affected_items": len(confirmed),
            "suspected_items": len(suspected),
            "review_items": len(uncertain),
            "confirmed_error_rate": rate,
            "error_rate_denominator": denominator,
            "eligible_distinct_questions": eligible_questions,
            "run_ids": sorted({r["run_id"] for r in universe}),
            "rate_basis": "confirmed cases / stage-observed eligible cases; not a population error rate",
            "rate_review_required": True,
            "models": models,
            "categories": categories,
            "difficulties": _labels(meta_rows, "difficulty"),
            "content_domains": domains,
            "scope_breadth": breadth,
            "case_references": case_refs,
            "supporting_evidence": evidence,
            "missing_evidence": sorted(absent),
            "recommended_action": cp.action,
            "suggested_owner": cp.owner if confirmed else "REVIEW_REQUIRED",
            "risk_class": "EXECUTION_OR_DATA_BLOCKER"
            if code in policy.p0_causes
            else "ANSWER_EVIDENCE_REVIEW",
            "expected_effect": "UNVERIFIED_NOT_ESTIMATED",
            "review_required": True,
            "implementation_authorized": False,
            "depends_on": [],
            "dependency_semantics": "VALIDATION_PREREQUISITE_NOT_PROVEN_CAUSAL_CHAIN",
        }
        item["evidence_requests"] = _requests(item)
        item["readiness_state"] = (
            "CONFIG_VERSION_REQUIRED"
            if scope_missing
            else "READY_FOR_REVIEWED_IMPROVEMENT"
            if priority != "REVIEW_REQUIRED"
            else item["evidence_requests"][0]["status"]
        )
        items.append(item)
    for item in items:
        cases = {tuple(c.values()) for c in item["case_references"]}
        order = min((STAGE_ORDER.get(s, 9) for s in item["affected_pipeline_stages"]), default=9)
        for upstream in items:
            other_order = min(
                (STAGE_ORDER.get(s, 9) for s in upstream["affected_pipeline_stages"]), default=9
            )
            other_cases = {tuple(c.values()) for c in upstream["case_references"]}
            if other_order < order and upstream["confirmed_affected_items"] and cases & other_cases:
                item["depends_on"].append(upstream["improvement_id"])
        item["depends_on"].sort()
    items.sort(
        key=lambda x: (
            x["work_queue"] == "EVIDENCE_REVIEW",
            PRIORITIES.index(x["priority"]),
            -x["confirmed_affected_items"],
            -(x["confirmed_error_rate"] or 0),
            -x["scope_breadth"],
            -x["error_rate_denominator"],
            x["error_category"],
            x["improvement_id"],
        )
    )
    return {
        "policy": asdict(policy),
        "items": items,
        "overview": overview["overall"],
        "improvement_item_count": len(items),
        "unique_affected_execution_items": len(
            {(c["run_id"], c["round_index"], c["qid"]) for i in items for c in i["case_references"]}
        ),
        "effect_status": "NOT_VALIDATED",
        "automated_changes": False,
    }


def owner_handoffs(report):
    output = {k: [] for k in ("A", "B", "C", "A/B", "B/C", "REVIEW_REQUIRED")}
    for item in report["items"]:
        output.setdefault(item["suggested_owner"], []).append(item)
    return output
