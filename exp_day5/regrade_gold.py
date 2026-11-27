"""정정 Gold(review2) 재채점: 기존 저장 응답에서 '바뀐 문항만' 새 Gold 로 다시 채점하고 나머지는 기존 채점 캐시를 재사용한다.

생성 API 재호출 없음. 채점 호출은 (바뀐 문항 × 서로 다른 답변) 만큼만 발생한다.
- 기존 점수(옛 Gold)와 정정 점수(새 Gold)를 같은 표에 함께 낸다. 새 점수는 실제 재채점이 끝난 뒤에만 계산한다(--dry-run 은 호출 없이 대상만 센다).
- 바뀐 문항은 별도 캐시(--regrade-cache)에 key_facts·정답 문장까지 키에 넣어 저장한다 → 옛 Gold 의 캐시와 섞이지 않는다.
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
from .suff_audit import load_eval, load_records

_FIELDS = ("answerable", "key_facts", "gold_answer", "gold_evidence")


def changed_qids(old: dict, new: dict) -> list[str]:
    """채점에 영향을 주는 필드(answerable·key_facts·gold_answer·gold_evidence)가 달라진 문항."""
    return sorted(
        q for q in new if q in old and any(old[q].get(f) != new[q].get(f) for f in _FIELDS)
    )


def _rkey(item: dict, answer: str) -> str:
    raw = json.dumps(
        [item["question"], item.get("key_facts"), item.get("gold_answer"), answer],
        ensure_ascii=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


class SplitGrader:
    """바뀐 문항은 정정 캐시(키에 Gold 포함)로, 나머지는 기존 캐시로 채점한다. grade_run 인터페이스는 Grader 와 같다."""

    def __init__(self, base, regrade, changed: set[str], dry_run: bool = False) -> None:
        self.base, self.regrade, self.changed, self.dry_run = base, regrade, changed, dry_run
        self.pending: set[str] = set()
        self.cost = 0.0

    def grade_run(self, items: dict, recs: dict) -> dict[str, float | None]:
        keep = {q: it for q, it in items.items() if q not in self.changed}
        out = self.base.grade_run(keep, recs) if keep else {}
        for q in self.changed & set(items):
            out.update(self._grade_changed(items[q], recs.get(q), q))
        return out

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
        key = _rkey(it, r["answer"])
        if key in self.regrade.cache:
            return {q: self.regrade.cache[key]["answer_score"]}
        if self.dry_run:
            self.pending.add(key)
            return {q: None}
        return {q: self._call(it, r["answer"], key)}

    def _call(self, it: dict, answer: str, key: str) -> float | None:
        # Grader._grade_one 은 (질문, 답변)으로 캐시하므로 정정 Grader 의 캐시 키를 Gold 포함 키로 바꿔 한 번만 호출한다.
        import exp_day5.llm_grade as lg

        orig = lg._key
        lg._key = lambda _q, _a: key
        try:
            rec = self.regrade._grade_one(it, answer)
        finally:
            lg._key = orig
        self.cost = self.regrade.cost
        return rec["answer_score"]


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
    base = Grader("configs/base.yaml", a.cache, 6)
    reg = Grader("configs/base.yaml", a.regrade_cache, 6)
    g_old = SplitGrader(base, reg, set(), a.dry_run)  # 옛 Gold: 전부 기존 캐시
    g_new = SplitGrader(base, reg, set(ch), a.dry_run)
    result: dict = {
        "new_gold_sha256": sha,
        "changed": ch,
        "dry_run": a.dry_run,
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
            s = summarize(items, g, [Path(d) for d in ds])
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
