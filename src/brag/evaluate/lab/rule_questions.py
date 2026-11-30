"""Offline typed rule generation. Source attestation and Gold approval are distinct."""

from __future__ import annotations

import random
from dataclasses import asdict, dataclass, replace

from brag.models import extract_models, in_scope_codes

from .candidate_validation import CandidateValidation, SourceVerification
from .contracts import CATEGORIES
from .corpus import digest, require_text
from .exam import question_hash
from .providers import Candidate, CandidateBundle, ResponseQuestion
from .review import GoldSidecar, KeyFact, Origin, Provenance, ReviewError, ReviewStatus

NEW_CATEGORIES = ("usage_setup", "troubleshooting", "qsg", "no_evidence")
CONTENT_DOMAINS = (
    "product_overview",
    "control_panel_lcd",
    "paper_document_handling",
    "printing",
    "copying",
    "scanning",
    "fax",
    "network_connectivity",
    "security",
    "web_management",
    "mobile_software",
    "troubleshooting",
    "maintenance",
    "consumables",
    "product_settings",
    "technical_specifications",
    "initial_setup_qsg",
)
SCOPE_BASES = (
    "real_time",
    "device_unique",
    "personal_environment",
    "future_schedule",
    "external_information",
)


@dataclass(frozen=True)
class VerifiedAtom:
    fact: KeyFact
    record: SourceVerification
    relation: str = "value"
    explicit_negative_scope: bool = False

    @property
    def fingerprint(self):
        return digest(asdict(self))

    def validate(self, corpus, models):
        self.fact.validate(corpus, models)
        self.record.validate(corpus)
        scope = self.fact.applicable_models or models
        if (
            self.record.fact_text_sha256 != digest(self.fact.text)
            or not set(scope) <= set(self.record.applicable_models)
            or not self.fact.supported_by(frozenset(self.record.references))
        ):
            raise ValueError("fact_source_binding")
        if self.relation not in {
            "value",
            "step",
            "condition",
            "cause",
            "action",
            "warning",
            "negative_support",
            "structure",
        }:
            raise ValueError("unknown_fact_relation")
        if self.relation == "negative_support" and not (
            self.explicit_negative_scope and self.record.explicit_negative_scope
        ):
            raise ValueError("negative_scope_not_explicit")


@dataclass(frozen=True)
class RuleTask:
    category: str
    request: str
    models: tuple[str, ...]
    atoms: tuple[VerifiedAtom, ...]
    domain: str
    tags: tuple[str, ...] = ()
    condition: str = ""
    scope_basis: str = ""
    scope_reason: str = ""
    selection: object = None

    @property
    def fingerprint(self):
        return digest(asdict(self))

    def validate(self, corpus, pins):
        require_text(self.request)
        if self.category not in CATEGORIES or self.domain not in CONTENT_DOMAINS:
            raise ValueError("invalid_category_or_domain")
        if not self.models or len(set(self.models)) != len(self.models):
            raise ValueError("model_scope_required")
        allowed = {m for d in corpus.documents for m in d.applicable_models}
        if not set(self.models) <= allowed:
            raise ValueError("out_of_scope_models")
        if any(not m.in_scope for m in extract_models(self.request)):
            raise ValueError("request_out_of_scope_model")
        if not set(in_scope_codes(self.request)) <= set(self.models):
            raise ValueError("request_model_scope")
        if self.category == "no_evidence":
            if self.atoms or self.scope_basis not in SCOPE_BASES or not self.scope_reason.strip():
                raise ValueError("scope_reason_required_not_search_absence")
        elif not self.atoms:
            raise ValueError("missing_facts")
        if len({a.fact.fact_id for a in self.atoms}) != len(self.atoms):
            raise ValueError("duplicate_fact")
        for atom in self.atoms:
            atom.validate(corpus, self.models)
            if not corpus.synthetic and atom.fingerprint not in pins:
                raise ValueError("source_attestation_required")
        if self.category == "qsg":
            if any(
                not r.document_id.startswith("QSG-")
                for a in self.atoms
                for op in a.fact.support_options
                for r in op
            ):
                raise ValueError("qsg_source_required")
        if self.category == "troubleshooting":
            roles = {a.relation for a in self.atoms}
            if "action" not in roles or not roles & {"cause", "condition"}:
                raise ValueError("unlinked_troubleshooting")
        if self.category in {"usage_setup", "qsg"} and not any(
            a.relation == "step" for a in self.atoms
        ):
            raise ValueError("ordered_steps_required")


@dataclass(frozen=True)
class ScopeSidecar(GoldSidecar):
    scope_basis: str = ""
    scope_reason: str = ""

    def validate(self, corpus):
        if (
            self.answerable is not False
            or self.key_facts
            or self.scope_basis not in SCOPE_BASES
            or not self.scope_reason.strip()
            or self.status != ReviewStatus.DRAFT
            or self.history
        ):
            raise ReviewError("scope_review_required")
        if self.corpus_fingerprint != corpus.fingerprint:
            raise ReviewError("corpus_changed")
        require_text(self.question_id)
        require_text(self.expected_answer)
        from .corpus import require_hash

        require_hash(self.question_sha256)
        self.provenance.validate(synthetic=corpus.synthetic)
        allowed = {m for d in corpus.documents for m in d.applicable_models}
        if not self.applicable_models or not set(self.applicable_models) <= allowed:
            raise ReviewError("invalid_models")

    def require_approved(self, corpus, reviewers=frozenset()):
        self.validate(corpus)
        raise ReviewError("scope_refusal_gold_not_approved")


@dataclass(frozen=True)
class RuleCandidate(Candidate):
    task: RuleTask | None = None
    attested_hashes: tuple[str, ...] = ()
    parent_candidate_id: str | None = None
    independent_fact_id: str = ""
    format_spec: object = None
    parent: object = None

    @property
    def domains(self):
        return (self.task.domain,) if self.task else ()

    @property
    def tags(self):
        return (
            (*self.task.tags, "format_following")
            if self.format_spec
            else (self.task.tags if self.task else ())
        )


def task_difficulty(task):
    # Format is not a difficulty factor.
    refs = {r for a in task.atoms for op in a.fact.support_options for r in op}
    if len(refs) > 1 or (len(task.models) > 1 and len(task.atoms) > 1):
        return "상"
    if (
        "document_hierarchy" in task.tags
        or task.condition
        or len(task.atoms) > 1
        or any(a.relation in {"step", "condition", "cause", "action"} for a in task.atoms)
    ):
        return "중"
    return "하"


def render_task(task):
    models = ", ".join(task.models)
    condition = f" 조건: {task.condition}." if task.condition else ""
    return f"{models}: {task.request}{condition}"


def build_rule(corpus, task, seed, *, pins=frozenset()):
    task.validate(corpus, pins)
    question = render_task(task)
    qid = "RULE-" + digest((task.fingerprint, seed))[:20]
    provenance = Provenance(
        Origin.SYNTHETIC if corpus.synthetic else Origin.PDF_SELF,
        task.fingerprint,
        "offline_rule",
        "1",
    )
    kwargs = dict(
        question_id=qid,
        question_sha256=question_hash(question),
        expected_answer="\n".join(a.fact.text for a in task.atoms)
        if task.atoms
        else "공식 고정 문서만으로 확인할 수 없습니다.",
        key_facts=tuple(a.fact for a in task.atoms),
        applicable_models=task.models,
        provenance=provenance,
        corpus_fingerprint=corpus.fingerprint,
    )
    if task.selection is not None:
        from .capability_questions import selection_answer

        kwargs["expected_answer"] = selection_answer(task, corpus)
    sidecar = (
        ScopeSidecar(
            **kwargs, answerable=False, scope_basis=task.scope_basis, scope_reason=task.scope_reason
        )
        if task.category == "no_evidence"
        else GoldSidecar(**kwargs)
    )
    sidecar.validate(corpus)
    return RuleCandidate(
        ResponseQuestion(qid, question),
        sidecar,
        task.request,
        "",
        task.condition,
        seed,
        task.category,
        task_difficulty(task),
        task,
        tuple(sorted(pins)),
        None,
        digest(
            (
                task.category,
                task.models,
                tuple(asdict(a.fact) for a in task.atoms),
                task.condition,
                task.scope_basis,
                task.scope_reason,
            )
        ),
    )


def generate_rules(corpus, tasks, category, requested, seed, *, pins=frozenset()):
    if category not in NEW_CATEGORIES or type(requested) is not int or requested < 1:
        raise ValueError("invalid_generation_request")
    items, issues, seen = [], [], set()
    ordered = sorted(tasks, key=lambda t: t.fingerprint)
    random.Random(seed).shuffle(ordered)
    for task in ordered:
        if task.category != category or task.fingerprint in seen:
            continue
        try:
            item = build_rule(corpus, task, seed, pins=pins)
        except ValueError as exc:
            issues.append(str(exc))
            continue
        seen.add(task.fingerprint)
        items.append(item)
        if len(items) == requested:
            break
    return CandidateBundle(tuple(items), corpus, seed, "typed-rules-1", requested, tuple(issues))


def validate_rule(candidate, corpus, source_records=()):
    reasons, supported = [], []
    try:
        if not isinstance(candidate, RuleCandidate) or candidate.task is None:
            raise ValueError("missing_rule_task")
        regenerated = build_rule(
            corpus, candidate.task, candidate.seed, pins=frozenset(candidate.attested_hashes)
        )
        original = replace(
            candidate,
            sidecar=replace(candidate.sidecar, status=ReviewStatus.DRAFT, history=()),
            parent_candidate_id=None,
            format_spec=None,
            parent=None,
        )
        if candidate.parent_candidate_id:
            # Variant construction is checked separately against its parent content.
            raise ValueError("variant_requires_parent_validation")
        if original != regenerated:
            raise ValueError("generated_content_changed")
        candidate.sidecar.validate(corpus)
        for atom in candidate.task.atoms:
            supported.append((atom.fact.fact_id, atom.record in source_records))
        if not all(ok for _, ok in supported):
            reasons.append("SOURCE_RECORD_REQUIRED")
    except (ValueError, TypeError, AttributeError) as exc:
        reasons.append(str(exc))
    valid = not reasons
    scope_only = candidate.category == "no_evidence"
    if valid and scope_only:
        reasons.append("SCOPE_POLICY_REVIEW_REQUIRED")
    return CandidateValidation(
        candidate.question.qid,
        valid,
        valid and not scope_only,
        ReviewStatus.AUTO_VALIDATED if valid and not scope_only else ReviewStatus.REVIEW_REQUIRED,
        tuple(reasons),
        tuple(supported),
        candidate.difficulty,
        candidate.sidecar.status,
    )


def rule_candidate_from_dict(obj, corpus):
    """Reconstruct only unchanged DRAFT rule payloads; never trust serialized status."""
    from .capability_questions import Condition, Predicate, format_variant
    from .corpus import EvidenceReference
    from .format_checks import FormatSpec

    def expression(value):
        if value is None:
            return None
        if "children" in value:
            return Condition(value["operator"], tuple(expression(v) for v in value["children"]))
        return Predicate(**value)

    def reference(value):
        return EvidenceReference(**value)

    def atom(value):
        f, r = dict(value["fact"]), dict(value["record"])
        f["applicable_models"] = tuple(f["applicable_models"])
        f["support_options"] = tuple(tuple(reference(v) for v in op) for op in f["support_options"])
        r["applicable_models"] = tuple(r["applicable_models"])
        r["references"] = tuple(reference(v) for v in r["references"])
        return VerifiedAtom(
            KeyFact(**f),
            SourceVerification(**r),
            value["relation"],
            value["explicit_negative_scope"],
        )

    if obj.get("parent_candidate_id"):
        parent = rule_candidate_from_dict(obj["parent"], corpus)
        spec = dict(obj["format_spec"])
        for key in ("required_columns", "required_keys"):
            spec[key] = tuple(spec[key])
        spec["key_types"] = tuple(tuple(pair) for pair in spec["key_types"])
        result = format_variant(parent, FormatSpec(**spec))
    else:
        t = dict(obj["task"])
        t["models"], t["tags"] = tuple(t["models"]), tuple(t["tags"])
        t["atoms"] = tuple(atom(v) for v in t["atoms"])
        t["selection"] = expression(t["selection"])
        result = build_rule(
            corpus, RuleTask(**t), obj["seed"], pins=frozenset(obj["attested_hashes"])
        )
    if digest(asdict(result)) != digest(obj):
        raise ReviewError("serialized_rule_changed_or_not_draft")
    return result
