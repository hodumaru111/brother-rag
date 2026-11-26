"""Competition MVP CLI. Human approval and credentials are never generated here."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

from ..self_eval_live.transport import MockTransport
from .competition_exam import prepare_exam, read_json, validate_bank, verify_gold_review
from .competition_run import check_preflight, execute, export_results, plan_execution
from .config import find_repo_root
from .exam_freeze import write_new
from .trace_commands import _local_cache

COMPETITION_COMMANDS = (
    "competition-candidates",
    "competition-prepare",
    "competition-plan",
    "competition-preflight",
    "competition-run",
    "competition-stop",
    "competition-report",
)


def register_competition_commands(sub):
    candidates = sub.add_parser("competition-candidates", help="자체 Gold 검수 목록 조회")
    candidates.add_argument("--bank", required=True)
    candidates.add_argument("--gold-review")
    candidates.add_argument("--authority")
    prepare = sub.add_parser("competition-prepare", help="승인된 자체 문제만 동결; Smoke는 별도")
    for key in ("bank", "gold-review", "authority", "out"):
        prepare.add_argument("--" + key, required=True, type=str)
    prepare.add_argument("--questions", type=int, default=0)
    prepare.add_argument("--smoke", action="store_true")
    prepare.add_argument("--qids", help="승인된 은행에서 고른 문항 ID(쉼표 구분) 부분 시험지")
    prepare.add_argument(
        "--full-bank",
        action="store_true",
        help="승인된 시험지 전체를 그대로 동결(문항 수 제한 없음)",
    )
    prepare.add_argument("--profiles-config")
    prepare.add_argument("--profile", default="balanced")
    prepare.add_argument("--difficulty", choices=["상", "중", "하", "혼합"], default="혼합")
    plan = sub.add_parser("competition-plan", help="동일 시험지·정책·대상·예산 실행 계약")
    for key in (
        "exam",
        "bank",
        "gold-review",
        "authority",
        "registry",
        "policy-id",
        "policy-version",
        "observation",
        "limits-config",
        "out",
    ):
        plan.add_argument("--" + key, required=True)
    plan.add_argument("--target", action="append", required=True)
    plan.add_argument("--repeats", type=int, choices=[1, 2], default=1)
    check = sub.add_parser("competition-preflight", help="외부 호출 없는 실제 실행 전 조건 확인")
    run = sub.add_parser(
        "competition-run", help="승인한 LOCAL/VM 자체 평가 또는 합성 Transport 검증"
    )
    for command in (check, run):
        command.add_argument("--plan", required=True)
        command.add_argument("--approval", required=True)
        command.add_argument("--out", required=True)
    run.add_argument("--approve-paid", action="store_true")
    run.add_argument("--resume", action="store_true")
    run.add_argument("--clear-stop", action="store_true")
    run.add_argument("--mock-replies")
    stop = sub.add_parser("competition-stop", help="다음 요청 전 안전 중단 요청")
    stop.add_argument("--run", required=True)
    report = sub.add_parser("competition-report", help="성적·문항별 비교·진단·우선순위 Export")
    report.add_argument("--plan", required=True)
    report.add_argument("--run", required=True)
    report.add_argument("--out", required=True)
    report.add_argument("--priority-policy")


def run_competition_command(args):
    try:
        root = find_repo_root()

        def local(p):
            return _local_cache(p, root)

        if args.cmd == "competition-candidates":
            bank = validate_bank(read_json(args.bank))
            approved = False
            if args.gold_review and args.authority:
                verify_gold_review(bank, read_json(args.gold_review), read_json(args.authority))
                approved = True
            print(
                json.dumps(
                    {
                        "scope": bank["scope"],
                        "approved": approved,
                        "approved_count": len(bank["items"]) if approved else 0,
                        "items": bank["items"],
                    },
                    ensure_ascii=False,
                )
            )
        elif args.cmd == "competition-prepare":
            exam = prepare_exam(
                args.bank,
                args.gold_review,
                args.authority,
                local(args.out),
                args.questions,
                profiles=args.profiles_config,
                profile=args.profile,
                difficulty=args.difficulty,
                smoke=args.smoke,
                full_bank=args.full_bank,
                qids=args.qids.split(",") if args.qids else None,
            )
            print(json.dumps({"status": "FROZEN_APPROVED_SELF_EXAM", "items": len(exam["items"])}))
        elif args.cmd == "competition-plan":
            path = Path(args.limits_config)
            if path.suffix.lower() not in {".yaml", ".yml"}:
                raise ValueError("limits_yaml_required")
            limits = yaml.safe_load(path.read_text("utf-8"))
            plan = plan_execution(
                args.exam,
                args.bank,
                args.gold_review,
                args.authority,
                args.target,
                registry=local(args.registry),
                policy_id=args.policy_id,
                policy_version=args.policy_version,
                observation_path=args.observation,
                repeats=args.repeats,
                limits=limits,
                out=local(args.out),
            )
            print(
                json.dumps(
                    {
                        "status": "PLAN_ONLY",
                        "subject_fingerprint": plan["subject_fingerprint"],
                        "total_runs": plan["total_runs"],
                    }
                )
            )
        elif args.cmd == "competition-preflight":
            plan = read_json(args.plan)
            result = check_preflight(plan, read_json(args.approval))
            write_new(local(args.out), result)
            print(json.dumps(result, ensure_ascii=False))
        elif args.cmd == "competition-run":
            factory = None
            if args.mock_replies:
                replies = {k: MockTransport(v) for k, v in read_json(args.mock_replies).items()}

                def factory(target):
                    return replies[target["label"]]

            result = execute(
                read_json(args.plan),
                args.approval,
                local(args.out),
                approve_paid=args.approve_paid,
                resume=args.resume,
                clear_stop=args.clear_stop,
                transport_factory=factory,
            )
            print(json.dumps(result))
        elif args.cmd == "competition-stop":
            run = local(args.run)
            read_json(run / "run_contract.json")
            if not (run / "STOP").exists():
                (run / "STOP").write_bytes(b"operator_stop_requested\n")
            print(json.dumps({"state": "STOP_REQUESTED"}))
        else:
            result = export_results(
                read_json(args.plan),
                local(args.run),
                local(args.out),
                priority_policy=args.priority_policy,
            )
            print(json.dumps(result, ensure_ascii=False))
        return 0
    except KeyboardInterrupt:
        print(json.dumps({"state": "INTERRUPTED_RESULTS_AND_RESERVATIONS_PRESERVED"}))
        return 130
    except (ValueError, OSError, TypeError, KeyError, RuntimeError) as exc:
        # Safe action codes only, never provider body, target URL, key or full exception.
        code = str(exc)
        safe = {
            "separate_explicit_paid_execution_approval_required",
            "fixture_approval_not_actual_approval",
            "independent_gold_review_not_verified",
            "gold_reviewer_not_authorized",
            "required_team_gold_reviews_missing",
            "source_review_incomplete",
            "approved_profile_category_difficulty_shortfall",
            "vm_internal_call_cost_bounds_or_complete_usage_unverified",
            "official_evaluation_state_unconfirmed",
            "interrupted_inflight_result_unknown_no_automatic_duplicate",
            "uncertain_cost_requires_reconciliation",
            "resume_plan_or_approval_changed",
        }
        if code not in safe and not re.fullmatch(r"approved_item_shortfall:[0-9]+", code):
            code = type(exc).__name__
        print(json.dumps({"state": "BLOCKED", "reason": code}))
        return 2
