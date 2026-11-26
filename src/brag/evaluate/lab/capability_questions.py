"""Conditional selection, document hierarchy and explicitly linked format variants."""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation

from .candidate_validation import SourceVerification
from .corpus import digest
from .exam import question_hash
from .format_checks import FormatSpec, check_format
from .providers import ResponseQuestion
from .review import KeyFact, ReviewStatus
from .rule_questions import RuleTask, VerifiedAtom, build_rule, validate_rule


@dataclass(frozen=True)
class Predicate:
    key: str
    operator: str
    value: str
    unit: str
    basis: str
    condition: str = ""


@dataclass(frozen=True)
class Condition:
    operator: str
    children: tuple[Predicate | Condition, ...]


def _leaves(expr):
    if isinstance(expr, Predicate):
        if expr.operator not in {"eq", "gt", "ge", "lt", "le", "min", "max"}:
            raise ValueError("invalid_comparison")
        if not expr.key or not expr.basis:
            raise ValueError("measurement_basis_required")
        if expr.operator not in {"min", "max"}:
            _number(expr.value)
        return (expr,)
    if not isinstance(expr, Condition) or expr.operator not in {"AND", "OR", "NOT"}:
        raise ValueError("invalid_condition")
    if not expr.children or (expr.operator == "NOT" and len(expr.children) != 1):
        raise ValueError("invalid_condition_arity")
    return tuple(p for child in expr.children for p in _leaves(child))


def _number(value):
    try:
        number = Decimal(value)
        if not number.is_finite():
            raise ValueError("nonfinite_measurement")
        return number
    except (InvalidOperation, TypeError):
        raise ValueError("scalar_measurement_required") from None


def selection_answer(task, corpus):
    leaves = _leaves(task.selection)
    table = {}
    # Every model x predicate needs an explicit, same-basis source record.
    for model in task.models:
        for p in leaves:
            rows = [
                a
                for a in task.atoms
                if model in a.record.applicable_models
                and a.record.fact_key == p.key
                and a.record.unit == p.unit
                and a.record.measurement_basis == p.basis
                and a.record.condition == p.condition
            ]
            if len(rows) != 1:
                raise ValueError("MISSING_OR_CONFLICTING_MODEL_FACTS")
            table[model, p] = _number(rows[0].record.value)

    def truth(model, expr):
        if isinstance(expr, Predicate):
            n = table[model, expr]
            if expr.operator in {"min", "max"}:
                fn = min if expr.operator == "min" else max
                return n == fn(table[m, expr] for m in task.models)
            target = _number(expr.value)
            return {
                "eq": n == target,
                "gt": n > target,
                "ge": n >= target,
                "lt": n < target,
                "le": n <= target,
            }[expr.operator]
        values = [truth(model, c) for c in expr.children]
        if expr.operator == "AND":
            return all(values)
        if expr.operator == "OR":
            return any(values)
        return not values[0]

    matched = [m for m in task.models if truth(m, task.selection)]
    return (
        (
            "조건 충족 모델: " + ", ".join(matched)
            if matched
            else "명시된 비교 대상 모델 중 조건을 충족하는 모델 없음."
        )
        + "\n"
        + "\n".join(a.fact.text for a in task.atoms)
    )


def describe_condition(expr):
    if isinstance(expr, Predicate):
        return f"{expr.key} {expr.operator} {expr.value} {expr.unit} (기준: {expr.basis}, 조건: {expr.condition})"
    return expr.operator + "(" + "; ".join(describe_condition(c) for c in expr.children) + ")"


def generate_selection(corpus, atoms, models, expr, seed, *, pins=frozenset()):
    task = RuleTask(
        "model_compare",
        "명시된 비교 대상 중 다음 조건을 만족하는 모델을 모두 고르세요: "
        + describe_condition(expr),
        tuple(models),
        tuple(atoms),
        "technical_specifications",
        ("conditional_selection",),
        condition=describe_condition(expr),
        selection=expr,
    )
    # build_rule invokes selection_answer: incomplete facts block instead of becoming 'none'.
    return build_rule(corpus, task, seed, pins=pins)


def generate_hierarchy(tree, node_id, models, seed, *, mode="path"):
    chain = tree.path(node_id)
    node = chain[-1]
    if mode == "path":
        proof_nodes = chain
        answer = " > ".join(n.title for n in chain)
        request = f"제품 메뉴가 아닌 설명서 목차에서 '{node.title}'의 전체 문서 경로를 쓰세요."
        if sum(n.title == node.title for n in tree.nodes.values()) > 1:
            request += " 상위 경로: " + " > ".join(n.title for n in chain[:-1]) + "."
        check = tree.check_path(answer, node_id, models=models)
    elif mode in {"children", "order", "neighbors"}:
        children = sorted(
            (n for n in tree.nodes.values() if n.parent_id == node_id), key=lambda n: n.order
        )
        if not children:
            raise ValueError("no_child_structure")
        proof_nodes = (*chain, *children)
        answer = " > ".join(n.title for n in children)
        request = f"설명서 '{' > '.join(n.title for n in chain)}'의 직접 하위 항목을 목차 순서로 모두 쓰세요."
        if mode == "neighbors":
            request += " 인접 항목의 앞뒤 순서도 유지하세요."
        check = tree.check_order(
            [n.title for n in children], [n.node_id for n in children], models=models
        )
    elif mode == "parent":
        if len(chain) < 2:
            raise ValueError("no_parent")
        proof_nodes = chain
        answer = " > ".join(n.title for n in chain[:-1])
        request = f"설명서 '{' > '.join(n.title for n in chain)}'의 상위 문서 경로를 쓰세요."
        check = tree.check_path(answer, node_id, models=models, include_leaf=False)
    elif mode == "models":
        proof_nodes = chain
        answer = ", ".join(node.applicable_models)
        request = f"설명서 '{' > '.join(n.title for n in chain)}'의 상위 제목에서 상속되는 적용 모델을 모두 쓰세요."
        check = tree.check_path(" > ".join(n.title for n in chain), node_id, models=models)
    else:
        raise ValueError("unknown_hierarchy_mode")
    if not all(n.source_verified for n in proof_nodes):
        raise ValueError("unverified_structure_or_model_scope")
    if check["status"] != "PASS":
        raise ValueError("unverified_structure_or_model_scope")
    refs = tuple(dict.fromkeys(n.reference for n in proof_nodes))
    fact = KeyFact("structure", answer, (refs,), tuple(models))
    record = SourceVerification(
        "document_structure",
        digest(answer),
        tree.corpus.fingerprint,
        refs,
        tuple(models),
        answer,
        "",
        "",
        "value",
        tree.corpus.synthetic,
        "verified_structure",
        tree.fingerprint,
    )
    atom = VerifiedAtom(fact, record, "structure")
    task = RuleTask(
        "multi_evidence",
        request,
        tuple(models),
        (atom,),
        "product_overview",
        (
            "document_hierarchy",
            "section_order" if mode in {"children", "order", "neighbors"} else "section_path",
        ),
    )
    return build_rule(tree.corpus, task, seed, pins=frozenset({atom.fingerprint}))


def format_instruction(spec):
    instructions = {
        "free_text": "자유 서술로 답하세요.",
        "path": "' > '로 구분한 문서 경로로 답하세요.",
        "numbered": "1.부터 순차 번호 목록으로 답하세요.",
        "bullets": "'- ' 글머리표 목록으로 답하세요.",
        "table": "헤더와 구분선이 있는 Markdown 표로 답하세요.",
        "json": "JSON 객체만 출력하세요. 코드 블록은 사용하지 마세요.",
        "one_line": f"'{spec.prefix}' 접두사 뒤 한 줄로만 답하세요.",
    }
    if spec.kind not in instructions:
        raise ValueError("unsupported_format")
    if spec.min_items < 1:
        raise ValueError("invalid_min_items")
    extra = (
        f" 최소 {spec.min_items}개 항목." if spec.kind in {"numbered", "bullets", "table"} else ""
    )
    if spec.required_keys:
        extra += " 필수 키: " + ", ".join(spec.required_keys) + "."
    if spec.required_columns:
        extra += " 필수 열: " + ", ".join(spec.required_columns) + "."
    if spec.key_types:
        extra += " 키 자료형: " + ", ".join(k + "=" + v for k, v in spec.key_types) + "."
    if spec.one_line:
        extra += " 줄바꿈 금지."
    if spec.allow_code_fence is True:
        raise ValueError("code_fence_variant_not_supported")
    return instructions[spec.kind] + extra


def format_variant(parent, spec: FormatSpec):
    if parent.parent_candidate_id:
        raise ValueError("nested_variant_not_supported")
    question = parent.question.question + " " + format_instruction(spec)
    qid = "VAR-" + digest((parent.question.qid, spec.__dict__))[:20]
    sidecar = replace(
        parent.sidecar,
        question_id=qid,
        question_sha256=question_hash(question),
        status=ReviewStatus.DRAFT,
        history=(),
    )
    return replace(
        parent,
        question=ResponseQuestion(qid, question),
        sidecar=sidecar,
        parent_candidate_id=parent.question.qid,
        parent=parent,
        format_spec=spec,
    )


def validate_variant(candidate, corpus, records):
    if not candidate.parent or candidate.parent_candidate_id != candidate.parent.question.qid:
        raise ValueError("missing_variant_parent")
    parent = validate_rule(candidate.parent, corpus, records)
    if not parent.structure_ok or format_variant(
        candidate.parent, candidate.format_spec
    ) != replace(
        candidate, sidecar=replace(candidate.sidecar, status=ReviewStatus.DRAFT, history=())
    ):
        raise ValueError("variant_or_parent_changed")
    candidate.sidecar.validate(corpus)
    return replace(parent, qid=candidate.question.qid, gold_status=candidate.sidecar.status)


def diagnose_variant_format(candidate, answer):
    return check_format(answer, candidate.format_spec, enhanced=True)
