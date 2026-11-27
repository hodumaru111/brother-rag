"""공통 매처·검증기 → ESG subq(#139) 연결부 (LLM 호출 0, 기본 꺼짐, 새 import 없음).

#139 `brag.subq` 는 공통 매처가 채울 `Describe`(요구사항 메타데이터 주입)와 `EvidenceVerifier`(요구사항 × 청크 → 검증 결과) 자리를 비워 두었다.
이 모듈은 F4 매처(`match`·`engine.analyze_ex`)와 사실 저장소를 그 자리에 꽂을 수 있는 구조적 어댑터를 제공한다.
#139 가 아직 이 브랜치에 병합되지 않아 `brag.subq` 를 import 하지 않고, 값 타입은 dataclasses.replace·문자열로만 맞춘다
(Requirement 는 frozen dataclass, State/Kind 는 StrEnum 이라 같은 문자열과 같다). 최종 통합 시 3줄 shim 은 docs 13.8 에 있다.

원칙(#139 와 동일)
- 요구사항의 requirement_id·text·models 는 바꾸지 않는다(Describe 계약). 검증된 attributes·constraints·subattributes·units·operator·kind 만 채운다.
- 매처가 이해하지 못한 하위 질문은 그대로 돌려준다(UNKNOWN 유지) — 단어·위치로 추측하지 않는다.
- 검증 결과는 SUPPORTED 와 UNKNOWN 뿐이다. 사실이 저장소에 있어도 그 원문 청크가 공급된 청크에 없으면 UNKNOWN(없다는 증명이 아님).
  CONFLICT·MISSING 은 의미 검증기 몫이며 여기서 주장하지 않는다. selector SATISFIED·engine TRUE 를 의미적 충족으로 승격하지 않는다:
  SUPPORTED 는 '질문이 묻는 (모델 × 항목)의 저장된 값 행이 공급 청크에 있고 그 청크가 해당 모델에 적용된다' 라는 구조적 사실만 뜻한다.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from brag.reason.engine import TRUE, FactStore, analyze_ex, evaluate

_KIND = {"lookup": "single", "filter": "conditions", "compare": "comparison"}


def describe_requirement(req: Any, store: FactStore) -> Any:
    """Requirement-like(frozen dataclass; text·models·requirement_id 보유)에 매처가 확인한 메타데이터를 채워 돌려준다. 이해 못 하면 그대로."""
    plan, info = analyze_ex(req.text, list(req.models), store)
    if plan is None:
        reason = info.get("reason", "")
        if reason in ("procedural", "cross_source"):
            return dataclasses.replace(req, kind="procedure")
        return req
    main = [c for c in plan.clauses if not c.aux]
    constraints: list[str] = []
    units: list[str] = []
    for c in main:
        if c.qualifier:
            constraints.append(f"qualifier:{c.qualifier}")
        constraints += [f"term:{t}" for t in c.terms]
        for t in c.cmps:
            constraints.append(f"cmp:{t.text}")
            units.append(t.unit)
        if c.negate:
            constraints.append(f"negate:{c.key[0]}")
    kind = _KIND.get(plan.kind, "unknown")
    if kind == "single" and len(main) > 1:
        kind = "compound"
    if plan.dropped or plan.uncovered or plan.unaccounted:
        kind = "unknown"  # 일부만 이해한 하위 질문은 종류를 단정하지 않는다
    return dataclasses.replace(
        req,
        attributes=tuple(c.key[0] for c in main),
        kind=kind,
        constraints=tuple(dict.fromkeys(constraints)),
        subattributes=tuple(info.get("asked") or ()),
        units=tuple(dict.fromkeys(units)),
        operator="UNKNOWN" if plan.op == "NONE" else plan.op,
    )


def make_describe(store: FactStore) -> Callable[[Any], Any]:
    return lambda req: describe_requirement(req, store)


@dataclass(frozen=True)
class StructuralCheck:
    """#139 Check(state, reason, witness_ids) 와 같은 모양(state 는 'supported'|'unknown' 문자열)."""

    state: str = "unknown"
    reason: str = "structural_verifier_unknown"
    witness_ids: tuple[str, ...] = ()


def verify_requirement(req: Any, chunks: Iterable[Any], store: FactStore) -> StructuralCheck:
    """하위 질문 요구사항의 (모델 × 항목) 값 행이 공급된 청크 안에 있는지 구조적으로 확인한다.

    모든 요구 모델·항목에 대해 ① 사실 저장소가 값을 갖고(TRUE) ② 그 값의 원문 청크가 공급 청크에 있으며 ③ 그 청크의 적용 모델에 해당 모델이 들어 있을 때만 supported.
    그 외(매처가 이해 못 함·값 없음/'-'·청크 미공급·모델 범위 불일치·일부만 이해)는 unknown 과 사유 — 없다는 증명이 아니다.
    """
    plan, info = analyze_ex(req.text, list(req.models), store)
    if plan is None:
        return StructuralCheck(reason=f"matcher_{info.get('reason', 'unavailable')}")
    if plan.dropped or plan.uncovered or plan.unaccounted:
        return StructuralCheck(reason="matcher_partial_understanding")
    by_id = {c.chunk_id: c for c in chunks}
    rows = [r for r in evaluate(plan, store).rows if not plan.clauses[r["clause"]].aux]
    if not rows:
        return StructuralCheck(reason="no_requirement_rows")
    witnesses: list[str] = []
    for r in rows:
        if r["state"] != TRUE:
            return StructuralCheck(reason=f"fact_not_stated:{r['why']}")
        got = [
            cid
            for c in r["cells"]
            for cid in c.chunk_ids
            if cid in by_id and r["model"] in by_id[cid].applicable_models
        ]
        if not got:
            return StructuralCheck(reason="fact_chunk_not_in_supplied_context")
        witnesses += [g for g in got if g not in witnesses]
    return StructuralCheck("supported", "stored_value_row_in_supplied_context", tuple(witnesses))


def make_verifier(store: FactStore) -> Callable[[Any, Iterable[Any]], StructuralCheck]:
    return lambda req, chunks: verify_requirement(req, chunks, store)
