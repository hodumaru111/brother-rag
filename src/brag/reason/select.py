"""요구사항 단위 근거 선택: Coverage-aware Selection · Dynamic Top-K · 관련도 quota(extra_rows) — 모두 기본 꺼짐 옵션, LLM 호출 0.

공통 기반: 결정론 엔진 분석기(engine.analyze_ex)와 의미 일치 검증기(match)로 질문을 (모델 × 항목) **요구사항**으로 나누고, 각 요구사항의 근거(관계 사실의 원본 청크)가
최종 컨텍스트에 들어 있는지 SATISFIED / MISSING / UNKNOWN 으로 판정한다. 기존 질문 분해 결과(하위 검색어)를 항목 발견에 재사용한다(추가 LLM 호출 없음).

- SATISFIED: 요구사항의 사실 청크가 컨텍스트에 있다
- MISSING:   사실은 저장소에 있으나 해당 청크가 컨텍스트에 없다(검색·조립 단계에서 탈락)
- UNKNOWN:   저장소에 그 칸이 없다(브로슈어에 기재 없음 또는 범위 밖) — 충분성을 판단할 수 없으므로 압축·삭제의 근거로 쓰지 않는다

세 기능은 독립 옵션이며 같은 요구사항 판정을 쓴다:
1. coverage  : MISSING 요구사항의 청크를 '기존 후보 범위 안에서만' 컨텍스트에 더한다(정답 페이지·각주 관계 유지, 높은 점수만으로 충분성 판정 금지).
2. dynamic_k : 모든 요구사항이 SATISFIED 이고 판단 불가·미충족이 없을 때만, 요구사항 근거와 앞쪽 head 개를 남기고 나머지 꼬리를 뺀다.
               뺀 뒤 요구사항을 다시 판정해 하나라도 잃으면 원래 컨텍스트로 되돌린다(AF F13 의 fallback 원칙). 확신이 없으면 줄이지 않는다.
3. rows_quota: extra_rows 후보를 요구사항별로 1개 이상 보장하는 순서로 고르고, 요구사항을 담은 사양 행은 글자 수로 자르지 않는다.
AF F12/F13(af_ultimate/assembler.py)의 '확신 있을 때만 줄이고 검증 실패면 원본 fallback' 규칙을 현 데이터(원자 관계 없음)에서 동작하도록 사실 저장소 기반으로 옮긴 것이다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from brag.reason.engine import TRUE, UNKNOWN, FactStore, analyze_ex, evaluate
from brag.reason.match import asked_dims
from brag.retrieve.relation import resolve_data_path
from brag.schemas import Chunk

SATISFIED, MISSING = "SATISFIED", "MISSING"
_PARTICLE = re.compile(r"(?:은|는|이|가|을|를|의|에서|에|와|과|로|도|만|인가요|인지|입니까)$")
_MODEL = re.compile(r"(?:HL|DCP|MFC)-\w+")
_QSTOP = {
    "얼마",
    "무엇",
    "알려",
    "알려주세요",
    "각각",
    "몇",
    "있나요",
    "되나요",
    "가능",
    "경우",
    "때",
    "어떤",
    "어떻게",
    "모델",
}
ROW_HARD_CAP = 800  # 요구사항을 담은 사양 행도 이 글자 수까지만(비정상적으로 긴 행 방지)
_STORES: dict[str, FactStore] = {}


@dataclass
class Requirement:
    model: str
    clause: str
    state: str  # TRUE/UNKNOWN(엔진 판단) → assess 후 SATISFIED/MISSING/UNKNOWN
    chunk_ids: list[str] = field(default_factory=list)
    status: str = UNKNOWN


def _store(path: str) -> FactStore:
    p = str(resolve_data_path(path))
    if p not in _STORES:
        _STORES[p] = FactStore.load(p)
    return _STORES[p]


class Selector:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.facts = _store(cfg["facts"])
        self.coverage = bool(cfg.get("coverage", False))
        self.dynamic_k = bool(cfg.get("dynamic_k", False))
        self.rows_quota = bool(cfg.get("rows_quota", False))
        self.term_coverage = bool(cfg.get("term_coverage", False))
        self.max_term_add = int(cfg.get("max_term_add", 2))
        self.min_term_rel = float(
            cfg.get("min_term_rel", 0.4)
        )  # 보충 청크는 질문 핵심어와 이 비율 이상 겹쳐야 한다
        self.max_term_df = int(
            cfg.get("max_term_df", 3)
        )  # 후보 중 이 수 이하의 청크에만 나오는 말만 '변별력 있는 요구 용어'로 본다
        self.max_add = int(cfg.get("max_add", 3))
        self.keep_head = int(cfg.get("keep_head", 3))
        self.min_rel = float(
            cfg.get("min_rel", 0.3)
        )  # dynamic_k: 질문 핵심어 겹침이 이 값 이상인 청크는 요구사항 근거가 아니어도 남긴다

    @property
    def enabled(self) -> bool:
        return self.coverage or self.dynamic_k or self.rows_quota or self.term_coverage

    # ───────── 요구사항 ─────────
    def requirements(
        self, question: str, models: list[str], subqueries: list[str] | None = None
    ) -> tuple[list[Requirement], dict]:
        """질문 → 요구사항 목록. 엔진이 다루지 못하는 질문(절차·범위 밖·속성 불일치·일부만 판단 가능)은 빈 목록 + 사유."""
        plan, info = analyze_ex(question, models, self.facts, subqueries)
        if plan is None:
            return [], {"applicable": False, **info}
        v = evaluate(plan, self.facts)
        reqs: list[Requirement] = []
        for r in v.rows:
            cl = plan.clauses[r["clause"]]
            if cl.aux:
                continue
            ids: list[str] = []
            for c in r["cells"]:
                for cid in c.chunk_ids:
                    if cid not in ids:
                        ids.append(cid)
            reqs.append(Requirement(r["model"], cl.key[0], r["state"], ids))
        # 질문의 모든 요구를 이해했는지(차원 불일치로 버린 항목·덮지 못한 차원·반영 안 된 항목 약어가 없는지). 아니면 줄이는 쪽(dynamic_k)은 쓰지 않는다
        complete = not (info.get("dropped") or info.get("uncovered") or info.get("unaccounted"))
        return reqs, {"applicable": True, "complete": complete, **info}

    @staticmethod
    def assess(reqs: list[Requirement], context_ids: set[str]) -> list[Requirement]:
        for q in reqs:
            if not q.chunk_ids:
                q.status = UNKNOWN
            elif any(c in context_ids for c in q.chunk_ids):
                q.status = SATISFIED
            else:
                q.status = MISSING
        return reqs

    # ───────── 1. Coverage-aware Selection ─────────
    def coverage_add(
        self, reqs: list[Requirement], context: list[Chunk], candidates: list[Chunk]
    ) -> tuple[list[Chunk], dict]:
        """MISSING 요구사항의 청크 중 '기존 후보'에 있는 것을 요구사항당 하나씩, 최대 max_add 개 더한다."""
        ctx = {c.chunk_id for c in context}
        self.assess(reqs, ctx)
        cand = {c.chunk_id: c for c in candidates}
        add: list[Chunk] = []
        unresolved: list[str] = []
        for q in reqs:
            if q.status != MISSING or len(add) >= self.max_add:
                continue
            pick = next(
                (cand[c] for c in q.chunk_ids if c in cand and c not in {a.chunk_id for a in add}),
                None,
            )
            if pick is None:
                unresolved.append(
                    f"{q.model}|{q.clause}"
                )  # 후보에도 없음 → 이 선택 단계로는 못 채운다(기록)
            else:
                add.append(pick)
        states = {s: sum(1 for q in reqs if q.status == s) for s in (SATISFIED, MISSING, UNKNOWN)}
        return add, {"states": states, "added": [c.chunk_id for c in add], "unresolved": unresolved}

    # ───────── 1b. 요구 용어 coverage (사실 저장소 밖 질문: 설명서 절차·각주·예외 조건) ─────────
    def term_coverage_add(
        self, question: str, context: list[Chunk], candidates: list[Chunk]
    ) -> tuple[list[Chunk], dict]:
        """질문의 변별력 있는 핵심어(예: 금지·예외 조건어) 중 최종 컨텍스트 어느 청크에도 없는데 '기존 후보' 의 소수 청크에는 있는 것이 있으면, 그 용어당 후보 순위가 가장 높은 청크를 더한다.

        사실 저장소(결정론 엔진) 범위 밖 질문은 요구사항 상태를 판정할 수 없어 coverage 가 동작하지 않는다 — 이 보완은 질문 용어가 근거에서 통째로 빠진 경우만 구제한다.
        어휘 일치는 '근거가 충분하다' 의 판정이 아니라 '빠져 있으니 후보에서 하나 더 보여 준다' 는 추가 규칙이며(삭제 근거로 쓰지 않음), 새 후보를 만들지 않고 후보 순위를 바꾸지 않는다.
        """
        terms = sorted((t for t in question_terms(question) if len(t) >= 3), key=len, reverse=True)
        body = re.sub(r"\s+", "", " ".join(c.text for c in context)).lower()
        cand_body = [(c, re.sub(r"\s+", "", c.text).lower()) for c in candidates]
        add: list[Chunk] = []
        missing = [t for t in terms if t not in body]
        for t in missing:
            if len(add) >= self.max_term_add:
                break
            holders = [c for c, b in cand_body if t in b]
            if not holders or len(holders) > self.max_term_df:
                continue  # 어느 후보에도 없거나 너무 흔한 말(변별력 없음)
            # 같은 용어를 가진 후보가 여럿이면 질문 핵심어와 본문·제목(절 경로)이 가장 많이 겹치는 것(동률이면 후보 순위 우선)
            qs = set(question_terms(question))
            scored = [
                (qrel(f"{c.text} {c.title} {c.section_path or ''}", qs), qrel(c.title, qs), -n, c)
                for n, c in enumerate(holders)
                if c not in add
            ]
            if not scored:
                continue
            best = max(scored, key=lambda x: (x[0] + x[1], x[2]))
            if best[0] >= self.min_term_rel and not any(
                t in re.sub(r"\s+", "", a.text).lower() for a in add
            ):
                add.append(best[3])
        return add, {"missing_terms": missing, "added": [c.chunk_id for c in add]}

    # ───────── 2. Dynamic Top-K ─────────
    def trim(
        self,
        reqs: list[Requirement],
        chunks: list[Chunk],
        complete: bool = False,
        question: str = "",
        protect: frozenset[str] | set[str] = frozenset(),
    ) -> tuple[list[Chunk], dict]:
        """확신 있을 때만 꼬리를 뺀다. 요구사항 근거 + 앞쪽 keep_head 개는 항상 남긴다. 검증 실패·불확실이면 원본 그대로."""
        ids = {c.chunk_id for c in chunks}
        self.assess(reqs, ids)
        states = [q.status for q in reqs]
        info: dict[str, Any] = {
            "states": {s: states.count(s) for s in (SATISFIED, MISSING, UNKNOWN)}
        }
        if not complete:  # 질문의 일부 요구를 이해하지 못했으면(예: 인식 못 한 항목) 근거를 줄이지 않는다 — 보호 대상이 불완전하다
            return chunks, {**info, "trimmed": [], "fallback": "incomplete_requirements"}
        if not reqs or any(s != SATISFIED for s in states):
            return chunks, {**info, "trimmed": [], "fallback": "not_confident"}
        protected = {c for q in reqs for c in q.chunk_ids if c in ids} | (set(protect) & ids)
        terms = question_terms(question)
        # 요구사항 근거 + 앞쪽 head + 질문 핵심어와 충분히 겹치는 청크(다른 문서·다른 값을 담은 관련 근거, 예: 설명서의 같은 항목)는 남긴다
        keep = [
            c
            for n, c in enumerate(chunks)
            if c.chunk_id in protected
            or n < self.keep_head
            or (bool(terms) and qrel(c.text, terms) >= self.min_rel)
        ]
        if len(keep) == len(chunks):
            return chunks, {**info, "trimmed": [], "fallback": "nothing_to_trim"}
        self.assess(
            reqs, {c.chunk_id for c in keep}
        )  # F13 식 검증: 줄인 뒤에도 모든 요구사항이 충족돼야 한다
        if any(q.status != SATISFIED for q in reqs):
            return chunks, {**info, "trimmed": [], "fallback": "verify_failed"}
        dropped = [c.chunk_id for c in chunks if c not in keep]
        return keep, {**info, "trimmed": dropped, "fallback": None}

    # ───────── 3. extra_rows 관련도 quota ─────────
    def order_rows(
        self, rows: list[Chunk], reqs: list[Requirement], question: str = ""
    ) -> list[Chunk]:
        """요구사항마다 사실 행을 1개 이상 먼저, 나머지는 질문 핵심어와 겹치는 정도(값이 있는 행 우선: 수치를 묻는 질문일 때)로, 동률이면 기존 순위대로.
        요구사항이 없으면 그대로."""
        if not reqs:
            return rows
        by_id = {c.chunk_id: c for c in rows}
        first: list[Chunk] = []
        for q in reqs:
            pick = next(
                (by_id[c] for c in q.chunk_ids if c in by_id and by_id[c] not in first), None
            )
            if pick is not None:
                first.append(pick)
        rest = [c for c in rows if c not in first]
        if question:
            terms = question_terms(question)
            numeric = bool(
                asked_dims(question)
            )  # 수치·개수·속도 등을 묻는 질문이면 값(숫자)이 있는 행이 '적용 모델 표' 같은 값 없는 행보다 먼저

            def score(c: Chunk) -> float:
                body = _MODEL.sub(" ", c.text)  # 모델 코드의 숫자는 값이 아니다
                return qrel(c.text, terms) + (0.1 if numeric and re.search(r"\d", body) else 0.0)

            rest = sorted(rest, key=lambda c: -score(c))  # 안정 정렬: 동점은 기존 검색 순위 유지
        return first + rest

    def required_ids(self, reqs: list[Requirement]) -> set[str]:
        return {c for q in reqs for c in q.chunk_ids}


def question_terms(question: str) -> set[str]:
    """질문의 핵심어(모델 코드·조사·일반 의문어 제외). 근거 청크와의 어휘 겹침(qrel)에만 쓴다."""
    out: set[str] = set()
    for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", _MODEL.sub(" ", question)):
        t = _PARTICLE.sub("", t) if len(t) > 2 else t
        if len(t) >= 2 and t not in _QSTOP:
            out.add(t.lower())
    return out


def qrel(text: str, terms: set[str]) -> float:
    """질문 핵심어 중 청크 본문에 있는 비율(관련도 하한 점검용, 의미 판정이 아님)."""
    if not terms:
        return 1.0
    body = re.sub(r"\s+", "", text).lower()
    return sum(1 for t in terms if t in body) / len(terms)


def row_text_limit(chunk_id: str, required: set[str], default_chars: int) -> int:
    """요구사항을 담은 사양 행은 default 보다 길어도 ROW_HARD_CAP 까지 자르지 않는다."""
    return max(default_chars, ROW_HARD_CAP) if chunk_id in required else default_chars


__all__ = ["MISSING", "SATISFIED", "TRUE", "Requirement", "Selector", "row_text_limit"]
