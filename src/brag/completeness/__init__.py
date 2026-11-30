"""생성 완결성 후보 F1(점검표)·F2(관계 점검)·F3(선택 검증). 각각 optimization.generation_completeness.* 독립 플래그, 기본 꺼짐."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CompletenessConfig:
    requirement_aware: bool = False  # F1
    requirement_safe: bool = False  # F1_SAFE: 점검표 머리말이 근거 계약(전부 근거 없음 → INSUFFICIENT_EVIDENCE)을 우선함을 밝힌다(기본 꺼짐)
    requirement_extended: bool = (
        False  # F1_EXT: F1 의 복합 질문 감지 확장(requirement_aware 와 함께 켠다, 기본 꺼짐)
    )
    relation_check: bool = False  # F2
    relation_attach: bool = False  # F2 옵션: 근거 조건 원문 덧붙임
    selective_verify: bool = False  # F3
    verify_prompt: str = "verify_c1"
    signals: tuple[str, ...] = ()
    compound_always: bool = False  # F3: 복합 질문이면 신호 없이도 검증(기본 꺼짐)

    @property
    def any(self) -> bool:
        return self.requirement_aware or self.relation_check or self.selective_verify

    @classmethod
    def from_opt(cls, opt: dict[str, Any]) -> CompletenessConfig:
        from brag.completeness.selective import ALL_SIGNALS

        g = opt.get("generation_completeness") or {}
        ra = g.get("requirement_aware") or {}
        rc = g.get("relation_check") or {}
        sv = g.get("selective_verify") or {}
        return cls(
            requirement_aware=bool(ra.get("enabled")),
            requirement_extended=bool(ra.get("enabled")) and bool(ra.get("extended", False)),
            requirement_safe=bool(ra.get("enabled")) and bool(ra.get("safe", False)),
            relation_check=bool(rc.get("enabled")),
            relation_attach=bool(rc.get("enabled")) and bool(rc.get("attach", False)),
            selective_verify=bool(sv.get("enabled")),
            verify_prompt=str(sv.get("prompt", "verify_c1")),
            signals=tuple(sv.get("signals") or ALL_SIGNALS),
            compound_always=bool(sv.get("compound_always", False)),
        )
