"""파이프라인 연결부 (기본 꺼짐: optimization.reasoning.enabled / optimization.footnote_attach.enabled).

Reasoner.prepare 는 질문을 결정론 엔진에 넣어 (1) 생성 질문 뒤에 붙일 [결정론 판단] 블록, (2) 판단 근거 청크 중 생성 근거에
빠진 것(실제 원문 청크, 최대 max_add 개)을 돌려준다. 엔진이 처리하지 못하는 질문(plan 없음)이나 정보가 없는 판단(모든 칸 없음)은
None 을 돌려주고, 호출자는 기존 RAG 그대로 진행한다(fallback). LLM 호출 없음.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from brag.reason.engine import UNKNOWN, FactStore, analyze_ex, evaluate, render
from brag.retrieve.relation import resolve_data_path
from brag.schemas import Chunk

BROCHURE = re.compile(r"브로슈어|카탈로그|제품\s*소개서")


@dataclass
class Prepared:
    hint: str
    add: list[Chunk]
    trace: dict[str, Any]


class Reasoner:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.facts = FactStore.load(resolve_data_path(cfg["facts"]))
        self.add_sources = bool(cfg.get("add_sources", True))
        self.max_add = int(cfg.get("max_add", 4))
        self.partial_facts = bool(
            cfg.get("partial_facts", False)
        )  # 복합 질문 일부만 이해해도 확인된 사실을 참고로 제공(결론 없음)
        self.stats = {"asked": 0, "applied": 0, "fallback": 0}

    def prepare(
        self,
        question: str,
        models: list[str],
        subqueries: list[str],
        context: list[Chunk],
        lookup,
    ) -> tuple[Prepared | None, dict[str, Any]]:
        self.stats["asked"] += 1
        plan, info = analyze_ex(
            question,
            models,
            self.facts,
            subqueries,
            partial_ok=getattr(self, "partial_facts", False),
        )
        if plan is None:
            self.stats["fallback"] += 1
            return None, {
                "applicable": False,
                **info,
            }  # reason: no_model·procedural·dim_mismatch·partial_condition 등
        verdict = evaluate(plan, self.facts)
        main = [r for r in verdict.rows if not plan.clauses[r["clause"]].aux]
        if all(r["state"] == UNKNOWN and r["why"] == "no_cell" for r in main):
            self.stats["fallback"] += 1
            return None, {"applicable": False, "reason": "no_facts", "kind": plan.kind}
        # 적용 관문: 코드 판단이 RAG 에 더하는 것이 있을 때만 쓴다 — 여러 모델 비교·판정, 브로슈어를 지정한 질문, 또는
        # '-'·미기재·조건 누락처럼 3상태 구분이 필요한 칸이 있을 때. 값 하나를 묻는 단순 조회는 기존 RAG 로 둔다.
        gated = (
            len(models) >= 2
            or plan.kind in ("filter", "compare")
            or bool(BROCHURE.search(question))
            or any(r["state"] == UNKNOWN and r["why"] != "no_cell" for r in main)
        )
        if not gated:
            self.stats["fallback"] += 1
            return None, {"applicable": False, "reason": "simple_lookup", "kind": plan.kind}
        have = {c.chunk_id for c in context}
        add: list[Chunk] = []
        if self.add_sources:
            for cid in verdict.chunk_ids:
                if cid in have or len(add) >= self.max_add:
                    continue
                ch = lookup(cid)
                if ch is not None:
                    add.append(ch)
        numbers = {c.chunk_id: i + 1 for i, c in enumerate(list(context) + add)}
        hint = render(verdict, numbers)
        self.stats["applied"] += 1
        tr = {
            "applicable": True,
            "kind": plan.kind,
            "op": plan.op,
            "clauses": [c.key[0] for c in plan.clauses],
            "states": {
                f"{r['model']}|{r['clause']}": r["state"] + ":" + r["why"] for r in verdict.rows
            },
            "added": [c.chunk_id for c in add],
            "per_model": verdict.result.get("per_model"),
            "asked": info.get("asked"),
            "dropped": info.get("dropped"),
            "uncovered": info.get("uncovered"),
        }
        return Prepared(hint, add, tr), tr
