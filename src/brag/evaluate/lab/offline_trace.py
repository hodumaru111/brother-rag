"""Pinned offline trace intake. No response Adapter, inference API or body logging."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

from brag.models import TARGET_MODELS

from .contracts import CATEGORIES, ErrorType, Grade, Outcome
from .corpus import require_hash
from .diagnostic_contracts import (
    DIAGNOSTIC_POLICY_VERSION,
    DiagnosticInput,
    DiagnosticStatus,
    EvidencePointer,
    Execution,
    FactRequirement,
    FactSupport,
    ReviewCheck,
    Stage,
    StageTrace,
)
from .materials import ImportPolicy, _secret
from .paths import _no_links, validate_run_id
from .rule_questions import CONTENT_DOMAINS

FORMAT = "lab-offline-trace-1"
STAGES = ("source", "chunk", "retrieval", "rerank", "context", "response", "citation")
COMPONENTS = (
    "chunking",
    "retrieval",
    "rerank",
    "generation",
    "embedding",
    "model",
    "reasoning",
    "runtime",
)
IDENTITY = ("corpus_version", "index_version", "config_fingerprint", "exam_sha256", "gold_sha256")
FLAG_FIELDS = ("verified", "model_match", "conditions_complete", "footnotes_complete")
META_FIELDS = ("category", "difficulty", "domains", "models", "profile", "document_types")


def text(value):
    if not isinstance(value, str) or not value.strip() or "\n" in value or _secret(value):
        raise ValueError("invalid_trace_identifier")


def boolean(value, nullable=False):
    if nullable and value is None:
        return
    if type(value) is not bool:
        raise ValueError("trace_boolean")


def number(value):
    if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
        raise ValueError("invalid_trace_number")


def unique(values, key):
    ids = [v[key] for v in values]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate_trace_" + key)


def page_key(doc, page):
    return f"page:{doc}:{page}"


def chunk_key(chunk_id):
    return "chunk:" + chunk_id


@dataclass(frozen=True)
class OfflineTrace:
    canonical_json: str
    source_sha256: str
    source_path: str

    @property
    def data(self):
        return json.loads(self.canonical_json)


def validate_bundle(obj, *, corpus=None):
    if obj.get("format") != FORMAT:
        raise ValueError("trace_format")
    if obj.get("origin") not in {"synthetic_fixture", "approved_non_hidden"}:
        raise ValueError("hidden_or_unknown_trace_origin")
    text(obj.get("source_ref"))
    identity = obj["identity"]
    validate_run_id(identity["run_id"])
    for key in IDENTITY:
        value = identity.get(key)
        if value is not None:
            text(value)
            if key in {"config_fingerprint", "exam_sha256", "gold_sha256"}:
                require_hash(value)
    if identity.get("diagnostic_policy_version") != DIAGNOSTIC_POLICY_VERSION:
        raise ValueError("diagnostic_policy_mismatch")
    comp = identity.get("components", {})
    if not isinstance(comp, dict) or set(comp) - set(COMPONENTS):
        raise ValueError("trace_components")
    for v in comp.values():
        if v is not None:
            text(v)
    documents = obj["documents"]
    if not isinstance(documents, list) or not documents:
        raise ValueError("trace_documents_required")
    unique(documents, "document_id")
    docs = {}
    for d in documents:
        text(d["document_id"])
        if type(d["pages"]) is not int or d["pages"] < 1:
            raise ValueError("trace_page_count")
        if not isinstance(d["models"], list) or not set(d["models"]) <= set(TARGET_MODELS):
            raise ValueError("document_model_scope")
        if d.get("kind") not in {"manual", "qsg", None}:
            raise ValueError("trace_document_kind")
        if obj["origin"] == "approved_non_hidden":
            if corpus is None:
                raise ValueError("approved_corpus_required")
            text(obj.get("authorization_ref"))
            original = corpus.document(d["document_id"])
            if (
                d.get("sha256") != original.document_sha256
                or d["pages"] != original.pages
                or set(d["models"]) != set(original.applicable_models)
            ):
                raise ValueError("approved_document_mismatch")
        docs[d["document_id"]] = d
    refs = {page_key(d["document_id"], p) for d in documents for p in range(1, d["pages"] + 1)}
    if not isinstance(obj["items"], list) or not obj["items"]:
        raise ValueError("trace_items_required")
    keys = set()
    for item in obj["items"]:
        key = (item["round_index"], item["qid"])
        if type(key[0]) is not int or key[0] < 0:
            raise ValueError("trace_round")
        text(key[1])
        if key in keys:
            raise ValueError("duplicate_trace_item")
        keys.add(key)
        binding = item["binding"]
        if (binding.get("run_id"), binding.get("qid"), binding.get("round_index")) != (
            identity["run_id"],
            key[1],
            key[0],
        ):
            raise ValueError("trace_run_qid_round_mixing")
        for field in IDENTITY:
            if field in binding and binding[field] != identity.get(field):
                raise ValueError("trace_version_mixing")
        meta = item.get("metadata") or {}
        if meta.get("category") not in {*CATEGORIES, None}:
            raise ValueError("trace_category")
        if meta.get("difficulty") not in {"하", "중", "상", None}:
            raise ValueError("trace_difficulty")
        if not set(meta.get("domains") or []) <= set(CONTENT_DOMAINS):
            raise ValueError("trace_domain")
        models = meta.get("models") or []
        if not set(models) <= set(TARGET_MODELS):
            raise ValueError("trace_model")
        if meta.get("profile") not in {
            None,
            "balanced",
            "baseline",
            "scale",
            "structure",
            "workflow",
            "integration",
            "custom",
        }:
            raise ValueError("trace_profile")
        chunks = item.get("chunks") or []
        unique(chunks, "chunk_id")
        local = set(refs)
        for c in chunks:
            text(c["chunk_id"])
            if (
                c["document_id"] not in docs
                or type(c["physical_page"]) is not int
                or not 1 <= c["physical_page"] <= docs[c["document_id"]]["pages"]
            ):
                raise ValueError("chunk_document_or_physical_page")
            if c.get("applicable_models") is not None and not set(c["applicable_models"]) <= set(
                docs[c["document_id"]]["models"]
            ):
                raise ValueError("chunk_models_outside_document")
            if c.get("chunk_text") is not None and not isinstance(c["chunk_text"], str):
                raise ValueError("chunk_text_type")
            if c.get("approved_text_ref") is not None:
                text(c["approved_text_ref"])
            for kind in ("retrieval", "rerank"):
                rank = c.get(kind + "_rank")
                if rank is not None and (type(rank) is not int or rank < 1):
                    raise ValueError("trace_rank")
                number(c.get(kind + "_score"))
            boolean(c.get("context_included"), True)
            order = c.get("context_order")
            if order is not None and (
                type(order) is not int or order < 1 or c.get("context_included") is not True
            ):
                raise ValueError("trace_context_order")
            local.add(chunk_key(c["chunk_id"]))
        for name in ("retrieval_rank", "rerank_rank", "context_order"):
            positions = [c[name] for c in chunks if c.get(name) is not None]
            if len(set(positions)) != len(positions):
                raise ValueError("duplicate_trace_rank_or_order")
        gold = item["gold"]
        boolean(gold["verified"])
        boolean(gold.get("answerable"), True)
        if gold["verified"] and (gold.get("answerable") is None or not gold.get("review_ref")):
            raise ValueError("gold_review_reference_required")
        facts = gold["facts"]
        unique(facts, "fact_id")
        for f in facts:
            text(f["fact_id"])
            for flag in ("requires_conditions", "requires_footnotes"):
                boolean(f.get(flag, False))
            if not isinstance(f["support_options"], list):
                raise ValueError("gold_support_options")
            for op in f["support_options"]:
                if not op or len(set(op)) != len(op) or not set(op) <= local:
                    raise ValueError("gold_reference_scope")
        stages = item.get("stages") or {}
        if set(stages) - set(STAGES):
            raise ValueError("unknown_trace_stage")
        for stage, snapshot in stages.items():
            if snapshot is None:
                continue
            boolean(snapshot["complete"])
            ordered = snapshot["references"]
            if len(set(ordered)) != len(ordered) or not set(ordered) <= local:
                raise ValueError("stage_reference_scope")
            if not isinstance(snapshot.get("facts", []), list):
                raise ValueError("stage_facts")
            unique(snapshot.get("facts", []), "fact_id")
            for proof in snapshot.get("facts", []):
                if proof["fact_id"] not in {f["fact_id"] for f in facts}:
                    raise ValueError("unknown_stage_fact")
                boolean(proof.get("supported"), True)
                for flag in FLAG_FIELDS:
                    boolean(proof.get(flag), True)
                if proof.get("verified"):
                    text(proof.get("review_ref"))
                for op in proof.get("supporting_options", []):
                    if not op or len(set(op)) != len(op) or not set(op) <= set(ordered):
                        raise ValueError("stage_proof_scope")
                if proof.get("supported") is True and not proof.get("supporting_options"):
                    raise ValueError("positive_fact_without_proof")
            selected = snapshot.get("selected_references")
            if selected is not None and (
                stage not in {"retrieval", "rerank"}
                or len(set(selected)) != len(selected)
                or not set(selected) <= set(ordered)
            ):
                raise ValueError("selected_reference_scope")
        for name in ("retrieval", "rerank"):
            snapshot = stages.get(name)
            if snapshot is not None and snapshot["complete"]:
                if any(
                    c.get(name + "_rank") is not None
                    and chunk_key(c["chunk_id"]) not in snapshot["references"]
                    for c in chunks
                ):
                    raise ValueError("ranked_chunk_missing_from_stage")
        context = stages.get("context")
        if context is not None and context["complete"]:
            if any(
                c.get("context_included") is True
                and chunk_key(c["chunk_id"]) not in context["references"]
                for c in chunks
            ):
                raise ValueError("context_flag_reference_mismatch")
        response = item.get("response") or {}
        Execution(response.get("execution_status", "unknown"))
        boolean(response.get("abstained"), True)
        if response.get("text") is not None and not isinstance(response["text"], str):
            raise ValueError("response_text_type")
        if response.get("approved_ref") is not None:
            text(response["approved_ref"])
        if response.get("latency_ms") is not None:
            number(response["latency_ms"])
            if response["latency_ms"] < 0:
                raise ValueError("negative_latency")
        if response.get("citations") is not None and not set(response["citations"]) <= local:
            raise ValueError("citation_reference_scope")
        usage = response.get("usage")
        if usage is not None:
            for v in usage.values():
                if v is not None and (type(v) is not int or v < 0):
                    raise ValueError("usage_not_zero_if_missing")
        if item.get("grade") is not None:
            grade = item["grade"]
            if (grade["qid"], grade["round_index"]) != (key[1], key[0]):
                raise ValueError("grade_identity_mixing")
        # All occurrences of the same chunk identity must describe the same content metadata.
    seen = {}
    for item in obj["items"]:
        for c in item.get("chunks") or []:
            static = {
                k: c.get(k)
                for k in (
                    "document_id",
                    "physical_page",
                    "applicable_models",
                    "chunk_text",
                    "approved_text_ref",
                )
            }
            if c["chunk_id"] in seen and seen[c["chunk_id"]] != static:
                raise ValueError("conflicting_chunk_identity")
            seen[c["chunk_id"]] = static
    return obj


def load_trace(path: Path, policy: ImportPolicy, *, corpus=None, expected_sha256=None):
    policy.validate()
    _no_links(path)
    if not path.is_absolute() or not any(
        path.resolve().is_relative_to(p.resolve()) for p in policy.allowed_roots
    ):
        raise ValueError("trace_path_not_authorized")
    if any(
        token in path.name.lower() for token in ("official_hidden", "hidden_eval", "runner_archive")
    ):
        raise ValueError("restricted_trace_path")
    if path.suffix.lower() not in {".json", ".jsonl"}:
        raise ValueError("trace_file_type")
    if path.stat().st_size > policy.max_bytes:
        raise ValueError("trace_size_limit")
    raw = path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and sha != expected_sha256:
        raise ValueError("trace_source_changed")
    content = raw.decode("utf-8-sig")
    if _secret(content):
        raise ValueError("secret_in_trace")
    try:
        from .format_checks import _pairs

        if path.suffix.lower() == ".jsonl":
            rows = [
                json.loads(s, object_pairs_hook=_pairs) for s in content.splitlines() if s.strip()
            ]
            obj = rows[0]
            if obj.pop("record_type") != "header":
                raise ValueError("trace_jsonl_header")
            obj["items"] = []
            for row in rows[1:]:
                if row.pop("record_type") != "item":
                    raise ValueError("trace_jsonl_item")
                obj["items"].append(row)
        else:
            obj = json.loads(content, object_pairs_hook=_pairs)
        validate_bundle(obj, corpus=corpus)
    except (KeyError, TypeError, AttributeError, IndexError, UnicodeError) as exc:
        raise ValueError("invalid_trace_structure") from exc
    bundle = OfflineTrace(json.dumps(obj, ensure_ascii=False, sort_keys=True), sha, str(path))
    for item in obj["items"]:
        to_diagnostic(bundle, item).validate()
    return bundle


def fact_result(item, stage, fact, *, references=None):
    snapshot = (item.get("stages") or {}).get(stage)
    if snapshot is None:
        return None, "UNAVAILABLE"
    proof = next((p for p in snapshot.get("facts", []) if p["fact_id"] == fact["fact_id"]), None)
    if proof is None or proof.get("verified") is not True:
        return None, "UNREVIEWED_FACT_SUPPORT"
    if proof.get("model_match") is False:
        return False, "WRONG_MODEL"
    if (item.get("metadata") or {}).get("models") and proof.get("model_match") is not True:
        return None, "MODEL_SCOPE_UNAVAILABLE"
    for required, flag, label in (
        ("requires_conditions", "conditions_complete", "CONDITION_MISSING"),
        ("requires_footnotes", "footnotes_complete", "FOOTNOTE_MISSING"),
    ):
        if fact.get(required, False):
            if proof.get(flag) is False:
                return False, label
            if proof.get(flag) is not True:
                return None, "QUALIFIER_UNAVAILABLE"
    targets = set(fact.get("models") or (item.get("metadata") or {}).get("models") or [])
    chunk_lookup = {chunk_key(c["chunk_id"]): c for c in item.get("chunks") or []}
    options = proof.get("supporting_options", [])
    if targets and options:
        conflicts = []
        for option in options:
            metadata = [
                chunk_lookup[ref].get("applicable_models") for ref in option if ref in chunk_lookup
            ]
            conflicts.append(
                bool(metadata)
                and all(v is not None for v in metadata)
                and not targets <= set(m for v in metadata for m in v)
            )
        if conflicts and all(conflicts):
            return None, "MODEL_METADATA_CONFLICT"
    supported = proof.get("supported")
    if supported is None:
        return None, "UNDETERMINED"
    if supported is False:
        return (False, "MISSING") if snapshot["complete"] else (None, "PARTIAL_SNAPSHOT")
    refs = set(snapshot["references"] if references is None else references)
    satisfied = any(set(op) <= refs for op in proof["supporting_options"])
    if satisfied:
        return True, "SUPPORTED"
    return (False, "MISSING") if snapshot["complete"] else (None, "PARTIAL_SNAPSHOT")


def to_diagnostic(bundle: OfflineTrace, item):
    evidence = [
        EvidencePointer("gold", Stage.GOLD, bundle.data["source_ref"], "declared_review_status")
    ]
    traces = []
    gold = item["gold"]
    verified = gold["verified"] and bundle.data["origin"] == "synthetic_fixture"
    # Actual candidate Gold cannot be promoted by importing a Boolean.
    facts = tuple(
        FactRequirement(f["fact_id"], tuple(tuple(op) for op in f["support_options"]))
        for f in gold["facts"]
    )
    for name in ("source", "chunk", "retrieval", "rerank", "context"):
        s = (item.get("stages") or {}).get(name)
        if s is None:
            continue
        stage = Stage(name)
        pointer = name
        evidence.append(
            EvidencePointer(pointer, stage, bundle.data["source_ref"], "audited_fact_trace")
        )
        support = []
        for f in gold["facts"]:
            value, _ = fact_result(item, name, f)
            p = next((p for p in s.get("facts", []) if p["fact_id"] == f["fact_id"]), {})
            support.append(
                FactSupport(
                    f["fact_id"],
                    value,
                    tuple(tuple(op) for op in p.get("supporting_options", []))
                    if value is True
                    else (),
                    (pointer,) if value is not None else (),
                )
            )
        traces.append(
            StageTrace(
                stage,
                s["complete"],
                tuple(s["references"]),
                tuple(support),
                (pointer,),
                tuple(s["selected_references"])
                if s.get("selected_references") is not None
                else None,
            )
        )
    response = item.get("response") or {}
    execution = Execution(response.get("execution_status", "unknown"))
    if execution == Execution.SUCCESS and response.get("abstained") is None:
        execution = Execution.UNKNOWN
    response_ids = ()
    if execution == Execution.SUCCESS:
        evidence.append(
            EvidencePointer(
                "response", Stage.GENERATION, bundle.data["source_ref"], "observed_response"
            )
        )
        response_ids = ("response",)
    evidence.append(
        EvidencePointer(
            "execution", Stage.EXECUTION, bundle.data["source_ref"], "observed_execution"
        )
    )
    citation_ids = ()
    if response.get("citations") is not None:
        evidence.append(
            EvidencePointer(
                "citation", Stage.CITATION, bundle.data["source_ref"], "observed_citations"
            )
        )
        citation_ids = ("citation",)
    grade = None
    grade_ids = ()
    if item.get("grade"):
        g = dict(item["grade"])
        g["outcome"] = Outcome(g["outcome"])
        g["error_type"] = ErrorType(g["error_type"]) if g.get("error_type") else None
        grade = Grade(**g)
        grade_ids = ("grade",)
        evidence.append(
            EvidencePointer("grade", Stage.GENERATION, bundle.data["source_ref"], "existing_grader")
        )
    checks = []
    from .diagnostic_contracts import POLICIES, Cause

    explicit_causes = {c["cause"] for c in item.get("checks") or []}
    for name, cause in (
        ("response", Cause.INTERPRETATION_ERROR),
        ("citation", Cause.CITATION_MISMATCH),
    ):
        snap = (item.get("stages") or {}).get(name)
        if (
            snap
            and execution == Execution.SUCCESS
            and any(fact_result(item, name, f)[0] is False for f in gold["facts"])
            and cause.value not in explicit_causes
        ):
            eid = "observed-" + name
            evidence.append(
                EvidencePointer(
                    eid, POLICIES[cause].stage, bundle.data["source_ref"], "audited_fact_mismatch"
                )
            )
            checks.append(ReviewCheck(cause, "FAIL", (eid,)))
    from .diagnostic_contracts import POLICIES, Cause

    for index, c in enumerate(item.get("checks") or []):
        cause = Cause(c["cause"])
        eid = "check-" + str(index)
        evidence.append(
            EvidencePointer(eid, POLICIES[cause].stage, c["review_ref"], "reviewed_comparison")
        )
        checks.append(
            ReviewCheck(cause, c["verdict"], (eid,), DiagnosticStatus(c.get("status", "CONFIRMED")))
        )
    return DiagnosticInput(
        bundle.data["identity"]["run_id"],
        item["qid"],
        item["round_index"],
        bundle.data["origin"],
        verified,
        gold.get("answerable"),
        facts,
        execution,
        refused=response.get("abstained"),
        grade=grade,
        evidence=tuple(evidence),
        grade_evidence_ids=grade_ids,
        response_evidence_ids=response_ids,
        gold_evidence_ids=("gold",) if gold.get("review_ref") else (),
        traces=tuple(traces),
        checks=tuple(checks),
        execution_evidence_ids=("execution",),
        citations=tuple(response["citations"])
        if response.get("citations") is not None and execution == Execution.SUCCESS
        else None,
        citation_evidence_ids=citation_ids,
    )
