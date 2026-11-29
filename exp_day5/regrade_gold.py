"""정정 Gold(review2) 재채점: 기존 저장 응답에서 '바뀐 문항만' 새 Gold 로 다시 채점하고 나머지는 기존 채점 캐시를 재사용한다.

생성 API 재호출 없음. 채점 호출은 (바뀐 문항 × 서로 다른 답변) 만큼만 발생한다.
- 기존 점수(옛 Gold)와 정정 점수(새 Gold)를 같은 표에 함께 낸다. 새 점수는 실제 재채점이 끝난 뒤에만 계산한다(--dry-run 은 호출 없이 대상만 센다).
- 바뀐 문항은 별도 캐시(--regrade-cache)에 저장한다. 캐시 키는 이제 Grader 와 같은 채점 계약 지문(llm_grade.grade_identity: 프롬프트·모델·
  Gold·key_facts·답변 …)이라 옛 Gold 의 캐시와 섞이지 않는다(별도 키 함수·몽키패치 제거).
- 기존(옛 Gold) 채점 캐시는 옛 형식이므로 --legacy-cache 를 줄 때만 읽는다(역사적 재현; 결과에 legacy 표시). 주지 않으면 새 계약으로 다시 채점한다(유료).
- Evidence 분모·Composite·문항별 최저 집계·부당/정상 거부·거짓 답변 분류는 summarize() 가 새 answerable 표시로 다시 계산한다.
- 새 Gold 파일은 수정하지 않고 SHA-256 을 확인만 한다(--expect-sha).

    python -m exp_day5.regrade_gold --old eval/day5_dev_v3.jsonl --new <review2.jsonl> --expect-sha <sha> \\
        --env-file <.env> --out .cache/safe/regrade/result.json label=<폴더>[,<폴더>] ...
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from .final_table import summarize
from .llm_grade import grade_identity
from .suff_audit import load_eval, load_records

_FIELDS = ("answerable", "key_facts", "gold_answer", "gold_evidence")


def changed_qids(old: dict, new: dict) -> list[str]:
    """채점에 영향을 주는 필드(answerable·key_facts·gold_answer·gold_evidence)가 달라진 문항."""
    return sorted(
        q for q in new if q in old and any(old[q].get(f) != new[q].get(f) for f in _FIELDS)
    )


def _rkey(item: dict, answer: str, model: str = "") -> str:
    """정정 채점 캐시 키 — 채점 계약 전체 지문(llm_grade.grade_identity)의 얇은 별칭(호환용)."""
    return grade_identity(item, answer, model=model)


class SplitGrader:
    """바뀐 문항은 정정 캐시로, 나머지는 기존 캐시로 채점한다. grade_run 인터페이스는 Grader 와 같다."""

    def __init__(self, base, regrade, changed: set[str], dry_run: bool = False) -> None:
        self.base, self.regrade, self.changed, self.dry_run = base, regrade, changed, dry_run
        self.pending: set[str] = set()
        self.cost = 0.0
        self._memo: dict[str, float | None] = {}
        self.last_run_invalid: dict[str, str] = {}

    @property
    def legacy_hits(self) -> int:
        return getattr(self.base, "legacy_hits", 0) + getattr(self.regrade, "legacy_hits", 0)

    def grade_run(self, items: dict, recs: dict) -> dict[str, float | None]:
        keep = {q: it for q, it in items.items() if q not in self.changed}
        out = self.base.grade_run(keep, recs) if keep else {}
        self.last_run_invalid = dict(getattr(self.base, "last_run_invalid", {}) if keep else {})
        for q in self.changed & set(items):
            out.update(self._grade_changed(items[q], recs.get(q), q))
        return out

    def _identity(self, it: dict, answer: str) -> str:
        ident = getattr(self.regrade, "identity", None)
        return ident(it, answer) if ident else _rkey(it, answer)

    def _grade_changed(self, it: dict, r: dict | None, q: str) -> dict[str, float | None]:
        if r is None:
            return {}
        refused = r["status"] == "insufficient_evidence"
        if not it["answerable"]:
            return {q: 1.0 if refused else 0.0}
        if r["status"] != "answered" or refused or not (r.get("answer") or "").strip():
            return {q: 0.0}
        if not (it.get("key_facts") or []):
            return {q: None}
        key = self._identity(it, r["answer"])
        if key in self._memo:
            return {q: self._memo[key]}
        cached = self.regrade.cache.get(key)
        if cached is not None:
            return {q: cached["answer_score"]}
        if self.dry_run:
            self.pending.add(key)
            return {q: None}
        rec = self.regrade._grade_one(it, r["answer"])  # Grader 가 같은 지문으로 캐시·검증한다
        self.cost = self.regrade.cost
        self._memo[key] = rec["answer_score"]
        if rec["answer_score"] is None:
            self.last_run_invalid[q] = str(rec.get("reason", "invalid"))
        return {q: rec["answer_score"]}


def per_item(items: dict, grader, dirs: list[str], qids: list[str]) -> dict[str, list[dict]]:
    """바뀐 문항의 회차별 상태·점수(근거 표시용)."""
    out: dict[str, list[dict]] = {q: [] for q in qids}
    for d in dirs:
        recs = load_records(Path(d))
        sem = grader.grade_run({q: items[q] for q in qids if q in recs}, recs)
        for q in qids:
            if q in recs:
                out[q].append({"status": recs[q]["status"], "answer_score": sem.get(q)})
    return out


def compact(s: dict) -> dict:
    keys = (
        "runs",
        "n",
        "answer_sem",
        "evidence",
        "composite",
        "composite_min_of_runs",
        "unjust_refusal_per_run",
        "normal_refusal_per_run",
        "false_answer_per_run",
    )
    return {k: s[k] for k in keys}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--old", type=Path, required=True)
    ap.add_argument("--new", type=Path, required=True)
    ap.add_argument("--expect-sha")
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--cache", type=Path, default=Path(".cache/suff/grade_cache.jsonl"))
    ap.add_argument("--regrade-cache", type=Path, default=Path(".cache/safe/regrade/cache.jsonl"))
    ap.add_argument("--out", type=Path, default=Path(".cache/safe/regrade/result.json"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument(
        "--legacy-cache",
        action="store_true",
        help="옛 형식 채점 캐시를 읽는다(역사적 결과 재현 전용; 결과에 historical_replay 표시, 새 strict 점수로 쓰지 않는다)",
    )
    ap.add_argument("arms", nargs="+", help="label=폴더[,폴더...] (독립 회차)")
    a = ap.parse_args(argv)
    sha = hashlib.sha256(a.new.read_bytes()).hexdigest()
    if a.expect_sha and sha != a.expect_sha:
        print(f"새 Gold SHA-256 불일치: {sha}")
        return 2
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from .llm_grade import Grader

    old, new = load_eval(a.old), load_eval(a.new)
    ch = changed_qids(old, new)
    print(
        f"새 Gold SHA-256 {sha}\n바뀐 문항: {ch} (나머지 {len(new) - len(ch)}문항은 기존 채점 재사용)"
    )
    base = Grader("configs/base.yaml", a.cache, 6, legacy_ok=a.legacy_cache)
    reg = Grader("configs/base.yaml", a.regrade_cache, 6)
    g_old = SplitGrader(base, reg, set(), a.dry_run)  # 옛 Gold: 전부 기존 캐시
    g_new = SplitGrader(base, reg, set(ch), a.dry_run)
    result: dict = {
        "new_gold_sha256": sha,
        "changed": ch,
        "dry_run": a.dry_run,
        "historical_replay": a.legacy_cache,
        "note": "내부 대리 점수, 공식 점수 아님. 기존(옛 Gold)·정정(새 Gold) 모두 보존.",
        "arms": {},
    }
    print(
        f"{'구성':14}{'':>4}{'Answer':>7}{'Evid':>6}{'Comp':>6}{'최저':>6}{'부당':>5}{'정상':>5}{'거짓':>5}"
    )
    for spec in a.arms:
        label, _, dirs = spec.partition("=")
        ds = dirs.split(",")
        row = {}
        for tag, items, g in (("old", old, g_old), ("new", new, g_new)):
            if (
                a.dry_run and tag == "new"
            ):  # 호출 전에는 새 점수를 계산하지 않는다(대상 답변 수만 센다)
                per_item(items, g, ds, ch)
                continue
            s = summarize(items, g, [Path(d) for d in ds], historical_replay=a.legacy_cache)
            row[tag] = compact(s)
            print(
                f"{label:14}{tag:>4}{s['answer_sem']:7.3f}{s['evidence']:6.3f}{s['composite']:6.1f}"
                f"{s['composite_min_of_runs']:6.1f}{s['unjust_refusal_per_run']:5.1f}"
                f"{s['normal_refusal_per_run']:5.1f}{s['false_answer_per_run']:5.1f}"
            )
        row["changed_items_old"] = per_item(old, g_old, ds, ch)
        row["changed_items_new"] = per_item(new, g_new, ds, ch)
        result["arms"][label] = row
    result["grading_cost_usd"] = round(reg.cost, 4)
    result["pending_calls"] = len(g_new.pending)
    if a.dry_run:
        print(
            f"[dry-run] 필요한 채점 호출(서로 다른 답변): {len(g_new.pending)} — 새 점수는 계산하지 않음(None 포함)"
        )
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"재채점 호출 비용 ${reg.cost:.4f} → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
