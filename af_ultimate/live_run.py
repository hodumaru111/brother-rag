"""AF-ULTIMATE 실제 생성 평가 '안전 실행기' — 기존 실행기(tools/af_generation_live.py, 수정 없음)를 (회차, 팔) 단위로 호출하고 부족한 안전장치만 더한다.
기존 실행기가 이미 하는 일(재사용): 호출 직전 비용 예약·호출 수 상한·usage 원장·실패/타임아웃 시 즉시 중단·실행별 records/trace/config 저장.
이 래퍼가 추가하는 일: ① (세션·회차·팔·문항) 실행 ID ② 문항 단위 체크포인트(checkpoint.jsonl) ③ 중단 후 --resume(완료 문항 재호출 금지, 회차 간 답변 재사용 금지)
 ④ 전체 상한(USD·호출)을 회차·재개에 걸쳐 누적 강제 + 사전 상한 검증 ⑤ 예상 vs 실제 사용량 분리(summary.json) ⑥ 실패·타임아웃·재시도 기록(failures.jsonl)
 ⑦ 원문 응답(raw_responses.jsonl)·인용 매핑 보존 ⑧ API 키 비출력·산출물 키 패턴 검사.
사용: python -m af_ultimate.live_run --eval dev40 --arms AF-07d AF-ULT-ACC --qids <qid ...> --rounds 2 --max-usd 0.05 --max-calls 250 [--approve-live] [--mock] [--resume SESSION]
기본은 PLAN ONLY(API 0회). 실제 호출은 --approve-live + 환경변수 OPENAI_API_KEY."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
import brag.pipeline as _PL  # 소스 트리 고정: AF 실행기가 sys.path 앞에 다른 src 를 넣기 전에 먼저 불러온다
from af_ultimate.live import C0_ARMS, ULT

SESS_ROOT = Path(
    os.environ.get("AF_ULT_SESS_ROOT") or WORK / "af_ultimate" / "live_sessions"
)  # 시험에서만 AF_ULT_SESS_ROOT 로 재지정
OK_STATUS = {
    "answered",
    "insufficient_evidence",
}  # 정상 종료(정상 거부 포함). 그 외(timeout·*_error)는 실패로 기록
MAX_ATTEMPTS = 2  # 같은 (회차, 팔, 문항) 실패 후 재시도 허용 횟수(초과 시 사람 판단)
KEY_PATTERN = re.compile(r"sk-[A-Za-z0-9_\-]{16,}")
BUDGET = WORK / "af_c0" / "budget_model_c1.json"
HARD_CEILING_USD = 1.0  # 오타 방지용 세션 상한(넘기려면 --allow-high-cap)


def jl(p):
    return (
        [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]
        if Path(p).is_file()
        else []
    )


def ap(p, row):
    with Path(p).open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())


def now():
    return datetime.now().isoformat(timespec="seconds")


def run_key(session, rnd, arm, qid):
    return f"{session}:R{rnd}:{arm}:{qid}"


def plan_estimate(n_q, arms, rounds):
    """예상(추정) 비용·호출. budget_model.json(실측 원장 + 투영)을 쓰며 없으면 보수적 기본값."""
    m = json.loads(BUDGET.read_text(encoding="utf-8")) if BUDGET.is_file() else None

    from af_ultimate.budget import PROJ_ALIAS

    def src(a):  # 예산 모델 항목 이름(없으면 V2 기준 팔로 대체, 그것도 없으면 None=UNMEASURED)
        if m and a in m["arms"]:
            return a
        return PROJ_ALIAS.get(a) if m and PROJ_ALIAS.get(a) in m["arms"] else None

    def per_q(a):
        return m["arms"][src(a)]["projected_usd_per_q"] if src(a) else 0.00075

    # 예산 모델에 없는 팔은 비용을 모르는 것(UNMEASURED) — 임의 기본값으로 계획을 통과시키지 않는다(validate_caps 가 막는다)
    unmeasured = sorted(a for a in arms if m and src(a) is None)

    calls_mean = m["measured"]["calls_per_q_mean"] if m else 7.0
    calls_p95 = m["measured"]["calls_per_q_p95"] if m else 9
    recs = n_q * len(arms) * rounds
    return {
        "records": recs,
        "est_usd": round(sum(per_q(a) for a in arms) * n_q * rounds, 5),
        "est_calls_mean": round(calls_mean * recs),
        "est_calls_p95_basis": calls_p95 * recs,
        "unmeasured_arms": unmeasured,
    }


def validate_caps(est, max_usd, max_calls, allow_high=False, mock=False):
    """사전 상한 검증. 반환: 오류 목록(비어 있어야 실행 가능)."""
    err = []
    if not (math.isfinite(max_usd) and max_usd > 0):
        err.append("max-usd 가 유한한 양수가 아님")
    if not (isinstance(max_calls, int) and max_calls > 0):
        err.append("max-calls 가 양의 정수가 아님")
    if err:
        return err
    if est.get("unmeasured_arms") and not mock:  # mock 은 API 0 이라 비용 모델이 필요 없음
        err.append(
            f"예산 모델에 없는 팔(비용 UNMEASURED): {est['unmeasured_arms']} — 예산 모델을 갱신하기 전에는 실행 불가"
        )
    if max_usd > HARD_CEILING_USD and not allow_high:
        err.append(
            f"max-usd {max_usd} > 세션 상한 {HARD_CEILING_USD} (오타 방지; --allow-high-cap 으로만 허용)"
        )
    if max_usd < est["est_usd"] * 1.2:
        err.append(
            f"max-usd {max_usd} < 예상 비용 {est['est_usd']} × 1.2(여유) — 도중 중단될 가능성이 높음"
        )
    if max_calls < est["est_calls_p95_basis"] * 1.05:
        err.append(
            f"max-calls {max_calls} < 예상 호출 p95 기준 {est['est_calls_p95_basis']} × 1.05"
        )
    return err


def eval_rows(eval_name, qids, limit):
    import af_generation_eval as AF

    rows = AF.get_eval(eval_name)
    if qids:
        by = {r["qid"]: r for r in rows}
        miss = [q for q in qids if q not in by]
        if miss:
            raise SystemExit(f"평가셋에 없는 qid: {miss}")
        rows = [by[q] for q in qids]
    if limit:
        rows = rows[:limit]
    return rows


class Session:
    def __init__(self, name, mock):
        self.name = name
        self.dir = SESS_ROOT / (("mock-" if mock else "") + name)
        self.mock = mock
        self.ck = self.dir / "checkpoint.jsonl"
        self.fail = self.dir / "failures.jsonl"
        self.inv = self.dir / "invocations.jsonl"
        self.raw = self.dir / "raw_responses.jsonl"

    def done(self):
        return {r["run_key"] for r in jl(self.ck)}

    def attempts(self):
        a = {}
        for r in jl(self.fail):
            a[r["run_key"]] = a.get(r["run_key"], 0) + 1
        return a

    def spent(self):
        usd = calls = 0.0
        for r in jl(self.inv):
            if r.get("event") == "finish":
                usd += r["actual_usd"]
                calls += r["actual_calls"]
            elif r.get("event") == "correction":
                usd += r.get("usd", 0.0)
                calls += r.get("calls", 0)
        return usd, int(calls)


def live_dirs(root):
    return (
        {p.name for p in (root / "af_generation").glob("live-*")}
        if (root / "af_generation").is_dir()
        else set()
    )


def harvest(sess, live_dir: Path, rnd, arm, expected_qids, source):
    """실행기 산출물(records/usage/trace)에서 문항별 체크포인트·실패 기록·실제 사용량을 만든다. 반환: (actual_usd, actual_calls, n_ok)."""
    runs = sorted((live_dir / "runs").glob("*"))
    recs = jl(runs[-1] / "records.jsonl") if runs else []
    ledger_arms = {r.get("arm") for r in jl(live_dir / "usage.jsonl")}
    if (recs and any(r.get("config_name") != f"live_{arm}" for r in recs)) or (
        ledger_arms and ledger_arms != {arm}
    ):
        return 0.0, 0, 0  # 다른 팔(다른 세션)의 실행 폴더 — 이 세션의 체크포인트·사용량에 넣지 않음
    traces = (
        {t["qid"]: t for t in jl(runs[-1] / "trace.jsonl")}
        if runs and (runs[-1] / "trace.jsonl").is_file()
        else {}
    )
    ledger = jl(live_dir / "usage.jsonl")
    usage = {}
    usd = 0.0
    calls = 0
    for r in ledger:
        if r["event"] in ("completed", "failed"):
            u = usage.setdefault(
                r.get("qid"),
                {
                    "calls": 0,
                    "chat_in": 0,
                    "chat_out": 0,
                    "emb_tokens": 0,
                    "usd": 0.0,
                    "failed_calls": 0,
                },
            )
            u["calls"] += 1
            u["usd"] += r.get("cost_usd") or 0.0
            if r["event"] == "failed":
                u["failed_calls"] += 1
            if r["kind"] == "chat":
                u["chat_in"] += r.get("input_tokens") or 0
                u["chat_out"] += r.get("output_tokens") or 0
            else:
                u["emb_tokens"] += r.get("input_tokens") or 0
            usd += r.get("cost_usd") or 0.0
            calls += 1
    settled = {r["call_id"] for r in ledger if r["event"] in ("completed", "failed")}
    for r in ledger:  # 예약됐지만 완료·실패 기록이 없는 호출(강제 종료 등): 상한 안전을 위해 예약 상한액을 사용한 것으로 간주
        if r["event"] == "reserved" and r["call_id"] not in settled:
            u = usage.setdefault(
                r.get("qid"),
                {
                    "calls": 0,
                    "chat_in": 0,
                    "chat_out": 0,
                    "emb_tokens": 0,
                    "usd": 0.0,
                    "failed_calls": 0,
                },
            )
            u["calls"] += 1
            u["usd"] += r["reserved_usd"]
            u["unsettled_calls"] = u.get("unsettled_calls", 0) + 1
            usd += r["reserved_usd"]
            calls += 1
    n_ok = 0
    seen = set()
    for rec in recs:
        qid = rec["qid"]
        key = run_key(sess.name, rnd, arm, qid)
        seen.add(qid)
        st = rec["status"]
        tr = traces.get(qid, {})
        base = {
            "run_key": key,
            "session": sess.name,
            "round": rnd,
            "arm": arm,
            "qid": qid,
            "status": st,
            "brag_run_id": rec["run_id"],
            "live_dir": live_dir.name,
            "latency_ms": rec["latency_ms"],
            "retries": rec.get("retries", 0),
            "usage_source": source,
            "actual": usage.get(qid, {}),
            "citations": rec.get("citations", []),
            "citation_map": tr.get("af_ultimate_citation_map", []),
            "ts": now(),
        }
        if st in OK_STATUS:
            if key not in sess.done():
                ap(sess.ck, base)
                n_ok += 1
        else:
            ap(
                sess.fail,
                {
                    **base,
                    "error_stage": rec.get("error_stage"),
                    "error_message": (rec.get("error_message") or "")[:300],
                    "attempt": sess.attempts().get(key, 0) + 1,
                },
            )
    for qid in expected_qids:  # 호출은 시작됐으나 records 에 없는 문항(강제 종료 등) → 미완료 기록
        if qid not in seen and qid in usage:
            ap(
                sess.fail,
                {
                    "run_key": run_key(sess.name, rnd, arm, qid),
                    "round": rnd,
                    "arm": arm,
                    "qid": qid,
                    "status": "no_record",
                    "live_dir": live_dir.name,
                    "actual": usage[qid],
                    "attempt": sess.attempts().get(run_key(sess.name, rnd, arm, qid), 0) + 1,
                    "ts": now(),
                },
            )
    return usd, calls, n_ok


def eval_set_labels():
    """qid → 점수 집계 단위. DEV30(팀 승인 DEV) / ADD10(draft Gold, 잠정). STRUCTURE-100 은 Gold 미승인(DRAFT_NOT_APPROVED, execution_allowed=False)이라 이 실행기로 돌리지 않는다."""
    lab = {}
    for name, rel in (
        ("DEV30", "eval/dev_team.jsonl"),
        ("ADD10(잠정: draft Gold)", "eval/drafts/dev_team_add10_issue49.draft.jsonl"),
    ):
        for r in jl(REPO / rel):
            lab[r["qid"]] = name
    return lab


STRUCTURE100_STATUS = {
    "status": "DRAFT_NOT_APPROVED",
    "execution_allowed": False,
    "records": 100,
    "note": "독립 승인 Gold 없음 · DEV 와 겹칠 수 있는 문항 16 · 실행·후보 선택에 사용 금지(별도 승인 후 별도 평가)",
}


def write_summary(sess, args, est):
    labels = eval_set_labels()
    bs = {}
    for r in jl(sess.ck):
        d = bs.setdefault(
            f"{labels.get(r['qid'], 'OTHER')}|R{r['round']}:{r['arm']}",
            {"records": 0, "calls": 0, "chat_in": 0, "chat_out": 0, "usd": 0.0},
        )
        a = r.get("actual", {})
        d["records"] += 1
        d["calls"] += a.get("calls", 0)
        d["chat_in"] += a.get("chat_in", 0)
        d["chat_out"] += a.get("chat_out", 0)
        d["usd"] += a.get("usd", 0.0)
    ck = jl(sess.ck)
    by = {}
    for r in ck:
        d = by.setdefault(
            f"R{r['round']}:{r['arm']}",
            {
                "records": 0,
                "calls": 0,
                "chat_in": 0,
                "chat_out": 0,
                "usd": 0.0,
                "latency_ms_sum": 0.0,
            },
        )
        a = r.get("actual", {})
        d["records"] += 1
        d["calls"] += a.get("calls", 0)
        d["chat_in"] += a.get("chat_in", 0)
        d["chat_out"] += a.get("chat_out", 0)
        d["usd"] += a.get("usd", 0.0)
        d["latency_ms_sum"] += r["latency_ms"]
    usd, calls = sess.spent()
    s = {
        "session": sess.name,
        "mock": sess.mock,
        "usage_source": "mock_pseudo(글자 수 근사, 실제 비용 아님)"
        if sess.mock
        else "provider_usage(실측)",
        "by_set_round_arm": bs,
        "structure100": STRUCTURE100_STATUS,
        "estimated_plan": est,
        "caps": {"max_usd": args["max_usd"], "max_calls": args["max_calls"]},
        "actual": {
            "usd": round(usd, 6),
            "calls": calls,
            "records_completed": len(ck),
            "failures": len(jl(sess.fail)),
        },
        "by_round_arm": by,
        "updated": now(),
    }
    (sess.dir / "summary.json").write_text(
        json.dumps(s, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return s


def scan_for_keys(root: Path):
    hits = []
    for p in root.rglob("*"):
        if (
            p.is_file()
            and p.stat().st_size < 50_000_000
            and p.suffix in {".json", ".jsonl", ".yaml", ".md", ".txt", ".csv", ".log"}
        ):
            if KEY_PATTERN.search(p.read_text(encoding="utf-8", errors="ignore")):
                hits.append(str(p))
    return hits


def main(argv=None):
    ap_ = argparse.ArgumentParser()
    ap_.add_argument("--eval", default="dev40")
    ap_.add_argument("--arms", nargs="+")
    ap_.add_argument("--qids", nargs="+")
    ap_.add_argument("--limit", type=int)
    ap_.add_argument("--rounds", type=int, default=1)
    ap_.add_argument("--max-usd", type=float)
    ap_.add_argument("--max-calls", type=int)
    ap_.add_argument("--session")
    ap_.add_argument("--resume")
    ap_.add_argument("--approve-live", action="store_true")
    ap_.add_argument("--mock", action="store_true")
    ap_.add_argument("--allow-high-cap", action="store_true")
    ap_.add_argument(
        "--inject-crash-after",
        type=int,
        help="(mock 시험 전용) 시작한 문항이 N개가 되면 프로세스를 강제 종료",
    )
    ap_.add_argument(
        "--inject-fail-qid", nargs="+", help="(mock 시험 전용) 해당 문항의 생성 호출을 실패시킴"
    )
    a = ap_.parse_args(argv)
    import af_generation_eval as AF

    sess_name = a.resume or a.session or datetime.now().strftime("S%Y%m%d-%H%M%S")
    sess = Session(sess_name, a.mock)
    if a.resume:
        if not (sess.dir / "session.json").is_file():
            raise SystemExit(f"세션 없음: {sess.dir}")
        meta = json.loads((sess.dir / "session.json").read_text(encoding="utf-8"))
        for k in (
            "eval",
            "arms",
            "qids",
            "rounds",
        ):  # 재개 시 계획 변경 금지(다른 문항·팔을 같은 세션에 섞지 않음)
            v = getattr(a, k, None)
            if v not in (None, [], 1) and v != meta[k]:
                raise SystemExit(f"--resume 에서는 {k} 를 바꿀 수 없음({meta[k]})")
        a.eval, a.arms, a.qids, a.rounds = meta["eval"], meta["arms"], meta["qids"], meta["rounds"]
        a.max_usd = a.max_usd if a.max_usd is not None else meta["max_usd"]
        a.max_calls = a.max_calls if a.max_calls is not None else meta["max_calls"]
    if not a.arms or a.max_usd is None or a.max_calls is None:
        raise SystemExit("--arms, --max-usd, --max-calls 필수")
    rows = eval_rows(a.eval, a.qids, a.limit)
    qids = [r["qid"] for r in rows]
    unknown = [x for x in a.arms if x not in AF.ARMS and x not in ULT and x not in C0_ARMS]
    if unknown or len(set(a.arms)) != len(a.arms):
        raise SystemExit(f"팔 오류: {unknown or '중복'}")
    est = plan_estimate(len(qids), a.arms, a.rounds)
    errs = validate_caps(est, a.max_usd, a.max_calls, a.allow_high_cap, mock=a.mock)
    print(
        json.dumps(
            {
                "session": sess.name,
                "mock": a.mock,
                "eval": a.eval,
                "questions": len(qids),
                "arms": a.arms,
                "rounds": a.rounds,
                "estimate(추정)": est,
                "caps": {"usd": a.max_usd, "calls": a.max_calls},
            },
            ensure_ascii=False,
        )
    )
    if errs and a.mock and os.environ.get("AF_ULT_TEST_SKIP_CAP_VALIDATION"):
        errs = []  # mock 시험 전용(실제 실행에서는 무시)
    if errs:
        print("CAP VALIDATION FAILED:", *errs, sep="\n  - ")
        return 3
    if not a.approve_live:
        print("PLAN ONLY - NO API CALLS")
        return 0
    if not a.mock and not os.environ.get("OPENAI_API_KEY"):
        print("OPENAI_API_KEY 없음 — 실행 불가(키는 출력하지 않음)")
        return 4
    sess.dir.mkdir(parents=True, exist_ok=True)
    eval_sha = hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    if not a.resume:
        (sess.dir / "session.json").write_text(
            json.dumps(
                {
                    "session": sess.name,
                    "mock": a.mock,
                    "eval": a.eval,
                    "arms": a.arms,
                    "qids": qids,
                    "rounds": a.rounds,
                    "max_usd": a.max_usd,
                    "max_calls": a.max_calls,
                    "eval_rows_sha256": eval_sha,
                    "pipeline_src": str(_PL.__file__),
                    "created": now(),
                    "estimate": est,
                    "independent_rounds": "각 회차는 새 API 호출(질문 분해 포함, replay·캐시·답변 재사용 없음)",
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
    elif (
        json.loads((sess.dir / "session.json").read_text(encoding="utf-8"))["eval_rows_sha256"]
        != eval_sha
    ):
        raise SystemExit("평가 문항 SHA 가 세션 생성 시와 다름 — 재개 불가")
    out_root = (
        sess.dir
        / "executor_out"  # C 계열 개발 사본: 항상 세션 폴더 안(실행 중인 다른 세션과 출력 충돌 방지)
    )  # mock 산출물은 실제 af_generation 과 분리
    (out_root / "af_generation").mkdir(parents=True, exist_ok=True)
    recover_orphans(sess, out_root)
    import brag.run as RUN
    from brag.generate.llm import LLMClient

    orig_get_eval, orig_root, orig_ans, orig_complete = (
        AF.get_eval,
        AF.ROOT,
        RUN.answer_with_timeout,
        LLMClient.complete,
    )
    ctx = {"round": None, "arm": None, "qid": None}
    qmap = {r["question"]: r["qid"] for r in rows}
    started = [0]

    def ans(pipeline, question, timeout_s, trace=None):
        ctx["qid"] = qmap.get(question)
        started[0] += 1
        if a.inject_crash_after is not None and started[0] > a.inject_crash_after:
            os._exit(137)  # 시험 전용: 완료된 기록은 flush 된 상태에서 강제 종료
        return orig_ans(pipeline, question, timeout_s, trace)

    def complete(self, user, deadline, *, system=None, purpose="generate"):
        if (
            a.mock
            and a.inject_fail_qid
            and ctx["qid"] in a.inject_fail_qid
            and purpose == "generate"
        ):
            raise RuntimeError("injected failure (mock test)")
        try:
            text, calls = orig_complete(self, user, deadline, system=system, purpose=purpose)
        except Exception as e:
            ap(
                sess.raw,
                {
                    "round": ctx["round"],
                    "arm": ctx["arm"],
                    "qid": ctx["qid"],
                    "purpose": purpose,
                    "error": f"{type(e).__name__}: {e}"[:300],
                    "ts": now(),
                },
            )
            raise
        ap(
            sess.raw,
            {
                "round": ctx["round"],
                "arm": ctx["arm"],
                "qid": ctx["qid"],
                "purpose": purpose,
                "text": text,
                "calls": [c.model_dump(mode="json") for c in calls],
                "ts": now(),
            },
        )
        return text, calls

    RUN.answer_with_timeout = ans
    LLMClient.complete = complete
    rc = 0
    try:
        for rnd in range(1, a.rounds + 1):
            for arm in a.arms:
                done = sess.done()
                att = sess.attempts()
                blocked = [
                    q
                    for q in qids
                    if att.get(run_key(sess.name, rnd, arm, q), 0) >= MAX_ATTEMPTS
                    and run_key(sess.name, rnd, arm, q) not in done
                ]
                if blocked:
                    print(
                        f"중단: 재시도 한도({MAX_ATTEMPTS}) 초과 문항 {blocked} — 사람 확인 필요(failures.jsonl)"
                    )
                    rc = 2
                    raise StopIteration
                pending = [r for r in rows if run_key(sess.name, rnd, arm, r["qid"]) not in done]
                if not pending:
                    continue
                usd, calls = sess.spent()
                rem_usd, rem_calls = a.max_usd - usd, a.max_calls - calls
                if rem_usd <= 0 or rem_calls <= 0:
                    print("중단: 전체 상한 소진")
                    rc = 2
                    raise StopIteration
                before = live_dirs(out_root)
                ctx.update(round=rnd, arm=arm)
                inv = f"{sess.name}:R{rnd}:{arm}:{len(jl(sess.inv))}"
                ap(
                    sess.inv,
                    {
                        "event": "start",
                        "inv": inv,
                        "round": rnd,
                        "arm": arm,
                        "pending": [r["qid"] for r in pending],
                        "snapshot": sorted(before),
                        "rem_usd": rem_usd,
                        "rem_calls": rem_calls,
                        "ts": now(),
                    },
                )
                AF.get_eval = lambda name, _p=pending: list(_p)
                AF.ROOT = out_root
                from af_ultimate import live as L

                sys.argv = [
                    "live",
                    "--eval",
                    a.eval,
                    "--arms",
                    arm,
                    "--max-usd",
                    f"{rem_usd:.6f}",
                    "--max-calls",
                    str(rem_calls),
                    "--approve-live",
                ] + (["--mock"] if a.mock else [])
                err = None
                try:
                    L.main()
                except BaseException as e:
                    err = f"{type(e).__name__}"
                finally:
                    AF.get_eval = orig_get_eval
                    AF.ROOT = orig_root
                new = sorted(live_dirs(out_root) - before)
                u = c = n = 0
                for d in new:
                    du, dc, dn = harvest(
                        sess,
                        out_root / "af_generation" / d,
                        rnd,
                        arm,
                        [r["qid"] for r in pending],
                        "mock" if a.mock else "provider",
                    )
                    u += du
                    c += dc
                    n += dn
                ap(
                    sess.inv,
                    {
                        "event": "finish",
                        "inv": inv,
                        "round": rnd,
                        "arm": arm,
                        "live_dirs": new,
                        "actual_usd": u,
                        "actual_calls": c,
                        "completed": n,
                        "error": err,
                        "ts": now(),
                    },
                )
                write_summary(sess, vars(a), est)
                if err or n < len(pending):
                    print(
                        f"중단: R{rnd} {arm} 완료 {n}/{len(pending)} (오류: {err}) — 원인 확인 후 --resume {sess.name}"
                    )
                    rc = 2
                    raise StopIteration
    except StopIteration:
        pass
    finally:
        RUN.answer_with_timeout = orig_ans
        LLMClient.complete = orig_complete
        AF.get_eval = orig_get_eval
        AF.ROOT = orig_root
        s = write_summary(sess, vars(a), est)
        leaks = scan_for_keys(sess.dir)
        (sess.dir / "key_scan.json").write_text(
            json.dumps({"api_key_pattern_hits": leaks}), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "summary": s["actual"],
                    "usage_source": s["usage_source"],
                    "key_pattern_hits": len(leaks),
                    "session_dir": str(sess.dir),
                },
                ensure_ascii=False,
            )
        )
    return rc


def recover_orphans(sess, out_root):
    """강제 종료(finish 기록 없음)된 호출의 산출물을 찾아 체크포인트·사용량에 반영한다(재개 시 자동)."""
    evs = jl(sess.inv)
    started = [e for e in evs if e["event"] == "start"]
    finished = {e["inv"] for e in evs if e["event"] == "finish"}
    known = {d for e in evs if e["event"] == "finish" for d in e["live_dirs"]}
    for e in started:
        if e["inv"] in finished:
            continue
        new = sorted(live_dirs(out_root) - set(e["snapshot"]) - known)
        u = c = n = 0
        for d in new:
            du, dc, dn = harvest(
                sess,
                out_root / "af_generation" / d,
                e["round"],
                e["arm"],
                e["pending"],
                "mock" if sess.mock else "provider",
            )
            u += du
            c += dc
            n += dn
            known.add(d)
        ap(
            sess.inv,
            {
                "event": "finish",
                "inv": e["inv"],
                "round": e["round"],
                "arm": e["arm"],
                "live_dirs": new,
                "actual_usd": u,
                "actual_calls": c,
                "completed": n,
                "error": "recovered_after_kill",
                "ts": now(),
            },
        )
        print(f"복구: {e['inv']} → 체크포인트 {n}건, 사용량 ${u:.6f}/{c}호출 반영")


if __name__ == "__main__":
    sys.exit(main())

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
