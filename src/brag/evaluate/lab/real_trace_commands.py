"""실제 A/B 기록 진단 CLI: real-trace-register / real-trace-report. 읽기 전용 입력, 배타적(덮어쓰기 없음) 출력, API 호출 없음."""

from __future__ import annotations

import json
from pathlib import Path

from . import real_trace as RT
from .config import find_repo_root
from .paths import _no_links
from .trace_commands import _local_cache

COMMANDS = ("real-trace-register", "real-trace-report")


def register_real_trace_commands(sub):
    r = sub.add_parser(
        "real-trace-register",
        help="실제 A/B 기록 등록(원본 SHA-256 고정, 같은 원본 중복 등록 차단)",
    )
    r.add_argument(
        "--facts", required=True, help="real-trace-facts-1 사이드카(scripts/real_trace_facts.py)"
    )
    r.add_argument("--facts-sha", required=True)
    r.add_argument("--package", required=True, help="B 트레이스 패키지 ZIP")
    r.add_argument("--package-sha", required=True)
    r.add_argument("--llmops", required=True, help="A llmops_metrics.v1.jsonl")
    r.add_argument("--graded", required=True, help="A 잠정 채점 graded.json")
    r.add_argument("--registry", required=True)
    g = sub.add_parser(
        "real-trace-report",
        help="등록된 실제 기록의 오답 원인·단계별 사실·LLMOps 보고서(.cache/evaluation-lab 아래 새 폴더)",
    )
    g.add_argument("--registration", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--recommended", nargs="*", default=[], help="유료 평가 추천 후보")
    g.add_argument("--plan-mode-arms", nargs="*", default=[], help="계획 모드에 기록된 후보")
    g.add_argument("--questions", type=int, default=40)
    g.add_argument("--rounds", type=int, default=2)
    g.add_argument("--extra-questions", type=int, default=0, help="QSG·FMT 추가 문항 수")


def _abs(path):
    p = Path(path)
    if not p.is_absolute():
        raise ValueError("absolute_path_required")
    _no_links(p)
    return p


def register(args):
    root = find_repo_root()
    comp = {}
    facts, fsha = RT.load_facts(_abs(args.facts), expected_sha256=args.facts_sha)
    comp["facts"] = {"path": str(_abs(args.facts)), "sha256": fsha}
    b = RT.load_b_package(_abs(args.package), expected_sha256=args.package_sha)
    if facts["source"]["package_sha256"] != b["sha256"]:
        raise ValueError("facts_package_sha_mismatch")  # 사이드카가 이 패키지에서 만들어졌는지 확인
    comp["package"] = {"path": str(_abs(args.package)), "sha256": b["sha256"]}
    _, lsha = RT.load_llmops(_abs(args.llmops))
    comp["llmops"] = {"path": str(_abs(args.llmops)), "sha256": lsha}
    _, gsha = RT.load_a_graded(_abs(args.graded))
    comp["graded"] = {"path": str(_abs(args.graded)), "sha256": gsha}
    rec = RT.make_registration(comp)
    reg = _local_cache(args.registry, root)
    reg.mkdir(parents=True, exist_ok=True)
    _no_links(reg)
    path = reg / (rec["key"] + ".json")
    with path.open(
        "x", encoding="utf-8"
    ) as f:  # 같은 원본 재등록은 FileExistsError(중복 수집 방지)
        json.dump(rec, f, ensure_ascii=False, indent=2)
    return {"registration": str(path), "key": rec["key"], "records": len(facts["records"])}


def load_registered(path):
    reg = json.loads(_abs(path).read_text("utf-8"))
    if reg.get("format") != RT.REGISTRATION_FORMAT:
        raise ValueError("registration_format")
    c = reg["components"]
    if RT.make_registration(c)["key"] != reg["key"]:
        raise ValueError("registration_tampered")
    facts, _ = RT.load_facts(Path(c["facts"]["path"]), expected_sha256=c["facts"]["sha256"])
    b = RT.load_b_package(Path(c["package"]["path"]), expected_sha256=c["package"]["sha256"])
    llmops, _ = RT.load_llmops(Path(c["llmops"]["path"]))
    graded, _ = RT.load_a_graded(Path(c["graded"]["path"]))
    return reg, facts, b, llmops, graded


def per_record_cost(graded, arm="AF-U1-LITE-SEL"):
    rows = [v for (a, _q), v in graded.items() if a == arm]
    emb = sorted(r["calls"] - 2 for r in rows)
    return {
        "calls": {"rewrite": 1, "generate": 1, "embedding": sum(emb) / len(emb)},
        "usd": sum(r["usd"] for r in rows) / len(rows),
        "embedding_calls_distribution": {
            "min": emb[0],
            "p95": emb[int(0.95 * len(emb))],
            "max": emb[-1],
        },
    }


def report(args):
    root = find_repo_root()
    out = _local_cache(args.out, root)
    reg, facts, b, llmops, graded = load_registered(args.registration)
    shas = {k: v["sha256"] for k, v in reg["components"].items()}
    rep = RT.analyze(facts, b, graded, llmops, source_shas=shas)
    if args.recommended:
        pc = per_record_cost(graded)
        rep["paid_plan_review"] = RT.plan_review(
            per_record=pc, arms_recommended=args.recommended, arms_in_plan_mode=args.plan_mode_arms or args.recommended,
            questions=args.questions, rounds=args.rounds, extra_questions=args.extra_questions,
        )  # fmt: skip
        rep["paid_plan_review"]["calls_distribution"] = pc["embedding_calls_distribution"]
    out.mkdir(parents=True, exist_ok=False)  # 기존 폴더를 덮어쓰지 않음
    with (out / "real_trace_report.json").open("x", encoding="utf-8") as f:
        json.dump(rep, f, ensure_ascii=False, indent=1)
    with (out / "real_trace_report.md").open("x", encoding="utf-8") as f:
        f.write(RT.render_markdown(rep))
    return {
        "out": str(out),
        "records": rep["records"],
        "comparability": rep["comparability_A_vs_B"]["verdict"],
    }


def run(args):
    fn = {"real-trace-register": register, "real-trace-report": report}[args.cmd]
    try:
        print(json.dumps(fn(args), ensure_ascii=False))
        return 0
    except FileExistsError:
        print(json.dumps({"error": "already_registered_or_output_exists"}))
        return 3
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
