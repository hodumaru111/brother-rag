"""구성별 최종 비교표(의미 채점 캐시 재사용): Answer·Evidence·Composite·거부·거짓 답변·토큰 구성·P95 지연·독립 2회 최저점.

    python -m exp_day5.final_table --eval <eval.jsonl> --env-file <.env> label=<records 폴더>[,<폴더>...] ...

records 폴더: brag.run 산출(또는 api_replay --out 으로 API 변환을 거친 기록). 같은 라벨의 여러 폴더는 독립 반복으로 보고,
Composite(최저점)은 문항별로 두 회차의 최저 Answer·Evidence 로 계산한다(공식 Day-4 규칙의 내부 근사, 공식 점수 아님).
- 부당 거부: 정답형인데 거부 / 정상 거부: 근거 없음 문항에서 거부 / 거짓 답변: 근거 없음 문항에서 답함.
- 토큰: 질문 분해(rewrite) + 생성 입력 + 생성 출력(+기타). 캐시 적중 호출은 제외.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
from pathlib import Path

from .suff_audit import (
    DuplicateRecordError,
    EvalIntegrityError,
    load_eval,
    read_records,
    score_item,
)


def p95(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(0.95 * len(xs)))] if xs else 0.0


class IncompleteRunError(EvalIntegrityError):
    """기대 문항 중 기록이 없는 문항이 있다(누락·빈 회차). 누락은 분모에서 빠지지 않고 실패로 센다."""


class InvalidGradeError(EvalIntegrityError):
    """채점 실패(재시도 후에도 판정 규칙 위반)·key_facts 없음으로 점수가 없는 답변이 있다. 0점이 아니라 미채점이다."""


class LegacyGradeError(EvalIntegrityError):
    """옛 형식 채점 캐시(채점 계약 지문 없음)를 재사용했다. 새 strict 점수로는 인정하지 않는다."""


class RunContractError(EvalIntegrityError):
    """독립 반복 실행으로 인정할 수 없다(같은 폴더·같은 run_id·다른 설정/구성)."""


EVIDENCE_POLICIES = {
    "answerable_all": "분모 = 기대 문항 중 정답형 전체. 거부·오류·누락은 0, 답변은 쪽 AND 비율 (11/25 공식 정책에 대응하는 내부 기본)",
    "answered_graded": "분모 = 정답형 중 실제로 답했고 채점된 문항(거부·오류·누락 제외) — brag.evaluate.metrics 의 기존 정의",
}


def _norm_dir(d: Path) -> str:
    return os.path.normcase(os.path.realpath(d))


def _config_of(d: Path) -> str | None:
    """실행 폴더의 설정 스냅샷(config.json — api 변환 폴더면 부모) 지문. 없으면 None."""
    for cand in (d / "config.json", d.parent / "config.json" if d.name == "api" else None):
        if cand is not None and cand.exists():
            obj = json.loads(cand.read_text(encoding="utf-8"))
            return hashlib.sha256(
                json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()
    return None


def _meta_path(d: Path, name: str) -> Path | None:
    """실행 폴더의 설정·계약 파일(api 변환 폴더면 부모 폴더)."""
    for cand in (d / name, d.parent / name if d.name == "api" else None):
        if cand is not None and cand.exists():
            return cand
    return None


def _contract_of(d: Path) -> dict | None:
    f = _meta_path(d, "contract.json")
    if f is None:
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError as e:
        raise RunContractError(f"{f}: 계약 파일이 훼손됐다(JSON 오류)") from e


def inspect_contracts(
    dirs: list[Path],
    *,
    require_contract: bool = False,
    historical_replay: bool = False,
    allow_git_change: bool = False,
) -> str:
    """회차들의 설정 스냅샷·평가 계약(contract.json)이 같은 구성의 독립 반복으로 볼 수 있는지 검사한다. 상태를 돌려준다:
    "VERIFIED"(모든 회차의 계약이 같음) | "ABSENT"(계약 없음 — 구형 기록·합성 입력; 정식 평가가 아님).

    - 계약이 **일부 회차에만** 있으면(구형·신규 혼합) 항상 거부한다. 설정 스냅샷이 일부에만 있어도 거부한다.
    - 계약이 있는데 스냅샷이 없으면 거부. 계약 전체(평가셋·Judge 계약·**자산 파일 해시**·시간 제한 방식 등)가 같아야 한다 — git_sha 만
      allow_git_change 일 때 다를 수 있다. 같은 config.json 이어도 평가셋·Judge·자산이 다르면 독립 반복이 아니다.
    - require_contract(정식 평가)인데 계약이 전혀 없으면, historical_replay(명시적 역사적 재현)가 아닌 한 거부한다.
    """
    cfgs = [_meta_path(Path(d), "config.json") for d in dirs]
    cons = [_contract_of(Path(d)) for d in dirs]
    if any(c is None for c in cfgs) and any(c is not None for c in cfgs):
        raise RunContractError(
            "설정 스냅샷(config.json)이 일부 회차에만 있다 — 같은 구성인지 확인할 수 없다"
        )
    if any(c is None for c in cons) and any(c is not None for c in cons):
        raise RunContractError(
            "평가 계약(contract.json)이 일부 회차에만 있다 — 구형 기록과 신규 strict 기록을 섞어 집계할 수 없다(구형은 historical_replay 로 따로 집계)"
        )
    if all(c is None for c in cons):
        if require_contract and not historical_replay:
            raise RunContractError(
                "평가 계약(contract.json)이 없다 — 정식 평가는 계약이 있는 실행만 집계한다(구형 기록은 historical_replay=True 로 역사적 재현만)"
            )
        return "ABSENT"
    if any(c is None for c in cfgs):
        raise RunContractError("contract.json 은 있는데 config.json 이 없다 — 정본을 알 수 없다")
    first = cons[0]
    assert first is not None
    for d, c in zip(dirs, cons, strict=True):
        assert c is not None
        keys = sorted((set(first) | set(c)) - ({"git_sha"} if allow_git_change else set()))
        diff = [k for k in keys if _canon_json(first.get(k)) != _canon_json(c.get(k))]
        if diff:
            raise RunContractError(
                f"회차 간 평가 계약이 다르다 {diff}: {d} — 같은 평가셋·Judge 계약·자산의 독립 반복이 아니다"
                + (" (코드 변경만이면 allow_git_change)" if diff == ["git_sha"] else "")
            )
    return "VERIFIED"


def _canon_json(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


def check_independent_runs(dirs: list[Path], loaded: list[dict[str, dict]]) -> list[str]:
    """서로 다른 독립 실행인지 검사한다(같은 경로·같은 run_id·다른 구성/설정이면 RunContractError). run_id 목록 반환.

    결과 내용이 같다는 이유만으로 중복으로 보지 않는다 — 경로와 기록 메타만 본다.
    """
    seen: set[str] = set()
    for d in dirs:
        k = _norm_dir(Path(d))
        if k in seen:
            raise RunContractError(f"같은 실행 폴더를 독립 반복으로 두 번 지정했다: {d}")
        seen.add(k)
    run_ids: list[str] = []
    names: set[str] = set()
    for d, recs in zip(dirs, loaded, strict=True):
        ids = sorted({r["run_id"] for r in recs.values() if r.get("run_id")})
        if len(ids) > 1:
            raise RunContractError(f"한 회차({d}) 안에 서로 다른 run_id 가 섞였다 {ids}")
        for rid in ids:
            if rid in run_ids:
                raise RunContractError(f"run_id 중복({rid}): {d} — 독립 반복이 아니다")
            run_ids.append(rid)
        names |= {r["config_name"] for r in recs.values() if r.get("config_name")}
    # run_id 가 없거나 바꿔 붙인 복사본: 기록 파일이 바이트 단위로 같으면(시작 시각·지연 포함) 독립 실행이 아니라 복사본이다.
    # (내용 — 답변·점수 — 이 같다는 이유만으로는 중복으로 보지 않는다: run_id·시각이 다르면 바이트가 다르다)
    digests: dict[str, Path] = {}
    for d in dirs:
        f = Path(d) / "records.jsonl"
        if f.exists():
            h = hashlib.sha256(f.read_bytes()).hexdigest()
            if h in digests:
                raise RunContractError(
                    f"기록 파일이 바이트 단위로 같다: {digests[h]} ↔ {d} — 같은 실행의 복사본"
                )
            digests[h] = Path(d)
    if len(names) > 1:
        raise RunContractError(f"회차 간 config_name 불일치: {sorted(names)}")
    known = {x for x in (_config_of(Path(d)) for d in dirs) if x}
    if len(known) > 1:
        raise RunContractError(
            "회차 간 설정 스냅샷(config.json)이 다르다 — 같은 구성의 독립 반복이 아니다"
        )
    return run_ids


def summarize(
    items: dict,
    grader,
    dirs: list[Path],
    *,
    strict: bool = True,
    allow_missing: bool = False,
    last_wins: bool = False,
    allow_invalid: bool = False,
    ignore_unexpected: bool = False,
    historical_replay: bool = False,
    require_contract: bool = False,
    allow_git_change: bool = False,
    evidence_denominator: str = "answerable_all",
) -> dict:
    """한 구성(여러 독립 회차)의 지표를 dict 로 계산한다. 회차별 값은 draws 에 담는다.

    무결성(strict=True 기본): 기대 문항(items) 중 기록이 없으면 IncompleteRunError, 같은 qid 중복은 DuplicateRecordError(last_wins=True 면
    마지막 값으로 진행하고 n_duplicate 보고), 채점 실패·key_facts 없음은 InvalidGradeError(allow_invalid=True 면 0점 실패로 계산),
    기대 밖 qid 는 EvalIntegrityError(ignore_unexpected=True 면 명시 부분집합으로 무시), 옛 형식 채점 캐시 재사용은 LegacyGradeError
    (historical_replay=True 면 허용하되 결과에 표시), 같은 폴더·run_id·설정·**평가 계약(평가셋·Judge·자산 해시)** 불일치·한 회차 내 run_id 혼입·기록 파일 복사본은
    RunContractError. require_contract=True(정식 평가)면 계약 없는 기록도 거부(historical_replay 로만 허용 → HISTORICAL_REPLAY_NO_CONTRACT).
    allow_missing=True 면 누락을 실패(Answer 0·Evidence 0)로 세어 진행한다 — 결과는 DIAGNOSTIC 이며 정식 완료 점수가 아니다.
    strict=False 는 예외 발생만 끈다(누락은 여전히 실패로, 미채점은 0점으로 계산) — 결과 score_status="UNVERIFIED" 로 표시한다.
    evidence_denominator: EVIDENCE_POLICIES 참조(결과 evidence_policy 에 기록).
    """
    if evidence_denominator not in EVIDENCE_POLICIES:
        raise ValueError(f"evidence_denominator 는 {sorted(EVIDENCE_POLICIES)} 중 하나")
    if not items:
        raise EvalIntegrityError("평가셋(기대 문항)이 비어 있다")
    malformed = [
        q
        for q, it in items.items()
        if not isinstance(it, dict) or "answerable" not in it or "question" not in it
    ]
    if malformed:
        raise EvalIntegrityError(f"평가셋 항목에 question·answerable 이 없다: {malformed[:5]}")
    dirs = [Path(d) for d in dirs]
    if not dirs:
        raise IncompleteRunError("집계할 실행 폴더가 없다")
    expected = list(items)
    loaded: list[dict[str, dict]] = []
    n_dup = n_unexpected = 0
    for d in dirs:
        try:
            recs, dups = read_records(d)
        except FileNotFoundError as e:
            if strict:
                raise IncompleteRunError(str(e)) from e
            recs, dups = {}, []
        if dups and strict and not last_wins:
            raise DuplicateRecordError(f"{d}: 중복 qid {sorted(set(dups))}")
        n_dup += len(dups)
        extra = sorted(q for q in recs if q not in items)
        if extra and strict and not ignore_unexpected:
            raise EvalIntegrityError(f"{d}: 기대 밖 qid {extra[:5]} (총 {len(extra)}개)")
        n_unexpected += len(extra)
        loaded.append({q: r for q, r in recs.items() if q in items})
    run_ids = check_independent_runs(dirs, loaded) if strict else []
    contract_status = (
        inspect_contracts(
            dirs,
            require_contract=require_contract,
            historical_replay=historical_replay,
            allow_git_change=allow_git_change,
        )
        if strict
        else "UNCHECKED"
    )
    missing = [[q for q in expected if q not in recs] for recs in loaded]
    n_missing = sum(len(m) for m in missing)
    if n_missing and strict and not allow_missing:
        worst = max(range(len(dirs)), key=lambda i: len(missing[i]))
        raise IncompleteRunError(
            f"기대 {len(expected)}문항 중 누락 {n_missing}건(회차별 {[len(m) for m in missing]}), "
            f"예: {dirs[worst]} 의 {missing[worst][:5]} — allow_missing=True 면 실패로 계산(진단용)"
        )
    legacy_before = getattr(grader, "legacy_hits", 0)
    runs = []  # (기록, 의미 채점 점수, 미채점 qid 집합)
    invalid: list[tuple[str, str]] = []
    for recs in loaded:
        sem = grader.grade_run(items, recs)
        why = getattr(grader, "last_run_invalid", {}) or {}
        bad = {
            q
            for q, r in recs.items()
            if items[q]["answerable"]
            and r["status"] == "answered"
            and (r.get("answer") or "").strip()
            and sem.get(q) is None
        }
        invalid += [(q, str(why.get(q, "ungraded"))) for q in sorted(bad)]
        runs.append((recs, sem, bad))
    n_legacy = getattr(grader, "legacy_hits", 0) - legacy_before
    if invalid and strict and not allow_invalid:
        raise InvalidGradeError(
            f"미채점 {len(invalid)}건(예: {invalid[:3]}) — 점수 0 이 아니다. allow_invalid=True 면 0점 실패로 계산(진단용)"
        )
    if n_legacy and strict and not historical_replay:
        raise LegacyGradeError(
            f"옛 형식 채점 캐시 {n_legacy}건 재사용 — 새 strict 점수로 인정하지 않는다(historical_replay=True 로 역사적 재현만 허용)"
        )
    comps, rows, draws = [], {}, []
    unj = norm = false = 0
    tok = {"dec": 0, "in": 0, "out": 0, "oth": 0}
    lat: list[float] = []
    n_rec = 0
    status_counts: dict[str, int] = {}
    for recs, sem, bad in runs:
        ans, evi = [], []
        d_unj = d_norm = d_false = d_missing = 0
        for q in expected:
            it = items[q]
            r = recs.get(q)
            if r is None:  # 누락 = 실패. 분모에서 빠지지 않는다(정상 거부로도 세지 않는다)
                d_missing += 1
                a_q = 0.0
                e_q = 0.0 if it["answerable"] and evidence_denominator == "answerable_all" else None
                if e_q is not None:
                    evi.append(e_q)
                ans.append(a_q)
                rows.setdefault(q, []).append((a_q, e_q))
                status_counts["missing"] = status_counts.get("missing", 0) + 1
                continue
            s = score_item(it, r)
            a_q = (
                0.0 if q in bad else sem.get(q)
            )  # 미채점은 allow_invalid 일 때만 여기 온다(보수적 0점)
            if a_q is not None:
                ans.append(a_q)
            if it["answerable"]:
                e_q = s["evidence"] if s["evidence"] is not None else 0.0
                if evidence_denominator == "answered_graded" and r["status"] != "answered":
                    e_q = None  # 거부·오류는 분모에서 제외(brag.evaluate.metrics 의 기존 정의)
                else:
                    evi.append(e_q)
                d_unj += r["status"] == "insufficient_evidence"
            else:
                e_q = None
                d_norm += r["status"] == "insufficient_evidence"
                d_false += r["status"] == "answered"
            rows.setdefault(q, []).append((a_q, e_q))
            n_rec += 1
            status_counts[r["status"]] = status_counts.get(r["status"], 0) + 1
            for c in r.get("llm_calls", []):
                if c.get("cached"):
                    continue
                i, o = c.get("input_tokens", 0), c.get("output_tokens", 0)
                if c.get("purpose") == "rewrite":
                    tok["dec"] += i + o
                elif c.get("purpose") == "generate":
                    tok["in"] += i
                    tok["out"] += o
                else:
                    tok["oth"] += i + o
            if r.get("latency_ms"):
                lat.append(r["latency_ms"] / 1000)
        unj += d_unj
        norm += d_norm
        false += d_false
        ev_mean = statistics.mean(evi) if evi else None
        comps.append(
            None if ev_mean is None else 100 * (0.7 * statistics.mean(ans) + 0.3 * ev_mean)
        )
        draws.append(
            {
                "n": len(recs),
                "n_expected": len(expected),
                "n_missing": d_missing,
                "answer_sem": statistics.mean(ans),
                "evidence": ev_mean,
                "composite": comps[-1],
                "unjust_refusal": d_unj,
                "normal_refusal": d_norm,
                "false_answer": d_false,
            }
        )
    mins_a, mins_e = [], []
    for v in rows.values():
        aa = [x[0] for x in v if x[0] is not None]
        ee = [x[1] for x in v if x[1] is not None]
        if aa:
            mins_a.append(min(aa))
        if ee:
            mins_e.append(min(ee))
    a_all = [x[0] for vs in rows.values() for x in vs if x[0] is not None]
    e_all = [x[1] for vs in rows.values() for x in vs if x[1] is not None]
    k = len(runs)
    defects = bool(n_missing or invalid or n_dup or n_unexpected)
    if not strict:
        status = "UNVERIFIED"
    elif n_legacy:
        status = "HISTORICAL_REPLAY_LEGACY_CACHE"
    elif require_contract and contract_status == "ABSENT":
        status = "HISTORICAL_REPLAY_NO_CONTRACT"  # 계약 없는 구형 기록의 명시적 역사적 재현 — 신규 strict 점수가 아니다
    elif defects:
        status = "DIAGNOSTIC_INCOMPLETE"
    else:
        status = "COMPLETE_STRICT"
    valid = [c for c in comps if c is not None]
    item_min = (
        100 * (0.7 * statistics.mean(mins_a) + 0.3 * statistics.mean(mins_e)) if mins_e else None
    )
    return {
        "runs": k,
        "n": len(rows),
        "answer_sem": statistics.mean(a_all),
        "evidence": statistics.mean(e_all) if e_all else None,
        "composite": statistics.mean(valid) if valid else None,
        "composite_min_of_runs": item_min,
        # 집계 이름 구분: 회차 평균(composite) / 최악 회차 / 문항별 최저(= composite_min_of_runs, 공식 규칙의 내부 근사)
        "composite_run_mean": statistics.mean(valid) if valid else None,
        "composite_worst_run": min(valid) if valid else None,
        "composite_item_min": item_min,
        "unjust_refusal_per_run": unj / k,
        "normal_refusal_per_run": norm / k,
        "false_answer_per_run": false / k,
        "tokens_per_q": {
            "total": sum(tok.values()) / max(1, n_rec),
            "decompose": tok["dec"] / max(1, n_rec),
            "gen_input": tok["in"] / max(1, n_rec),
            "gen_output": tok["out"] / max(1, n_rec),
            "other": tok["oth"] / max(1, n_rec),
        },
        "p95_latency_s": p95(lat),
        "draws": draws,
        # ── 무결성 메타 ──
        "score_status": status,
        "complete": not defects,
        "n_expected": len(expected),
        "n_missing": n_missing,
        "n_duplicate": n_dup,
        "n_unexpected": n_unexpected,
        "n_invalid_grade": len(invalid),
        "n_legacy_grades": n_legacy,
        "status_counts": status_counts,
        "run_ids": run_ids,
        "contract_status": contract_status,
        "evidence_policy": evidence_denominator,
        "evidence_policy_detail": EVIDENCE_POLICIES[evidence_denominator],
        "answer_policy": "누락·오류·타임아웃·부당 거부=0, 근거 없음 문항은 정상 거부만 1, 정답형은 사실별 의미 채점 평균",
    }


def _fmt(v: float | None, width: int, nd: int) -> str:
    return f"{v:{width}.{nd}f}" if v is not None else f"{'-':>{width}}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--cache", type=Path, default=Path(".cache/suff/grade_cache.jsonl"))
    ap.add_argument("--only", help="쉼표로 구분한 qid 만 집계(명시 부분집합: 기대 밖 qid 는 무시)")
    ap.add_argument(
        "--allow-missing",
        action="store_true",
        help="누락을 실패로 계산해 진행(진단용, 정식 점수 아님)",
    )
    ap.add_argument(
        "--allow-invalid", action="store_true", help="미채점을 0점 실패로 계산해 진행(진단용)"
    )
    ap.add_argument(
        "--legacy-cache",
        action="store_true",
        help="옛 형식 채점 캐시 재사용을 허용(역사적 재현 전용 — 결과에 HISTORICAL_REPLAY 표시, 새 strict 점수 아님)",
    )
    ap.add_argument(
        "--evidence-policy", choices=sorted(EVIDENCE_POLICIES), default="answerable_all"
    )
    ap.add_argument("arms", nargs="+")
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    from .llm_grade import Grader

    items = load_eval(a.eval)
    if a.only:
        keep = set(a.only.split(","))
        items = {q: it for q, it in items.items() if q in keep}
    g = Grader("configs/base.yaml", a.cache, 6, legacy_ok=a.legacy_cache)
    print(
        f"{'구성':16}{'회':>2}{'n':>4}{'Answer':>7}{'Evid':>6}{'Comp':>6}{'최저점':>6}{'부당거부':>5}{'정상거부':>5}{'거짓답':>5}"
        f"{'tok/q':>7}{'(분해':>6}{'입력':>6}{'출력)':>6}{'P95s':>6}"
    )
    for spec in a.arms:
        label, _, dirs = spec.partition("=")
        s = summarize(
            items,
            g,
            [Path(d) for d in dirs.split(",")],
            allow_missing=a.allow_missing,
            allow_invalid=a.allow_invalid,
            ignore_unexpected=bool(a.only),
            historical_replay=a.legacy_cache,
            evidence_denominator=a.evidence_policy,
        )
        t = s["tokens_per_q"]
        print(
            f"{label:16}{s['runs']:2d}{s['n']:4d}{s['answer_sem']:7.3f}{_fmt(s['evidence'], 6, 3)}{_fmt(s['composite'], 6, 1)}"
            f"{_fmt(s['composite_min_of_runs'], 6, 1)}{s['unjust_refusal_per_run']:5.1f}{s['normal_refusal_per_run']:5.1f}{s['false_answer_per_run']:5.1f}"
            f"{t['total']:7.0f}{t['decompose']:6.0f}{t['gen_input']:6.0f}{t['gen_output']:6.0f}{s['p95_latency_s']:6.1f}"
            f"  [{s['score_status']} · Evidence 정책={s['evidence_policy']} · 누락 {s['n_missing']} · 미채점 {s['n_invalid_grade']}]"
        )
    print(f"(채점 호출 비용 ${g.cost:.4f}; 부당거부·정상거부·거짓답은 회차 평균 건수)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
