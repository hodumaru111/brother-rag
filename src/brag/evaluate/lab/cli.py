"""CLI: python -m brag.evaluate.lab.cli {run,resume,status,export}

저장 위치는 현재 worktree 의 `runs/evaluation_lab/<run_id>` 로 고정된다(`--out-root` 없음).
CLI 의 문자열 입력은 여기서 명시적으로 파싱하고, 내부 설정 객체는 `validate_config` 가 엄격히 검증한다.
"""

from __future__ import annotations

import argparse
import json
import sys

from .config import (
    ConfigError,
    LabConfig,
    MockProfile,
    StopConditions,
    find_repo_root,
    resolve_questions,
)
from .contracts import Difficulty, Mode
from .engine import (
    IntegrityError,
    LegacyRunError,
    LockedError,
    ResumePolicyError,
    SystemRunError,
    resume_run,
    run_active,
    start_run,
)
from .export import export_all, summarize, verify_export
from .paths import PathError, run_dir_for
from .storage import Store, is_legacy_run

EXIT_OK, EXIT_ERROR, EXIT_CONFIG, EXIT_INTEGRITY, EXIT_LOCKED = 0, 1, 2, 3, 4
EXIT_SYSTEM, EXIT_POLICY, EXIT_INTERRUPTED = 5, 6, 130
_MOCK_FLAGS = tuple(MockProfile.__dataclass_fields__)
_DIFF = {
    "low": Difficulty.LOW,
    "mid": Difficulty.MID,
    "high": Difficulty.HIGH,
    "mixed": Difficulty.MIXED,
}


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="brag.evaluate.lab.cli", description="Continuous RAG Evaluation Lab"
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="새 실행 시작")
    r.add_argument("--mode", default="quick", choices=[m.value for m in Mode])
    r.add_argument("--questions", type=int)
    r.add_argument("--difficulty", default="mixed", choices=list(_DIFF))
    r.add_argument("--repeat", type=int, default=1)
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--adapter", default="mock")
    r.add_argument("--run-id")
    r.add_argument("--reuse-exam", action="store_true")
    r.add_argument("--token-budget", type=int)
    r.add_argument("--stop-after", type=int)
    r.add_argument("--max-consecutive-errors", type=int)
    r.add_argument("--max-retries", type=int, default=1)
    for k in _MOCK_FLAGS:
        r.add_argument(
            f"--mock-{k.replace('_', '-')}", type=int, dest=f"mock_{k}", help="Mock 주입 비율(%%)"
        )
    rs = sub.add_parser("resume", help="중단된 실행 재개")
    rs.add_argument("--run-id", required=True)
    rs.add_argument("--stop-after", type=int)
    rs.add_argument("--max-consecutive-errors", type=int)
    rs.add_argument(
        "--approve-error-resume", metavar="REASON", help="반복 오류로 중단된 run 재개 승인 사유"
    )
    rs.add_argument(
        "--allow-code-change", metavar="REASON", help="코드가 바뀐 상태의 재개 허용 사유"
    )
    rs.add_argument("--policy-reason", metavar="REASON", help="중단 정책 변경 사유")
    st = sub.add_parser("status")
    st.add_argument("--run-id", required=True)
    ex = sub.add_parser("export")
    ex.add_argument("--run-id", required=True)
    ex.add_argument(
        "--verify", action="store_true", help="재생성 없이 산출물 세트의 완료 여부만 검증"
    )
    profile = sub.add_parser("profile-preview", help="자체 출제 프로필 미리보기(평가 실행 없음)")
    profile.add_argument("--profiles-config", required=True)
    profile.add_argument("--profile", default="balanced")
    profile.add_argument("--mode", choices=["quick", "standard", "full", "custom"])
    profile.add_argument("--questions", type=int)
    profile.add_argument("--seed", type=int)
    profile.add_argument("--difficulty", default="mixed", choices=list(_DIFF))
    profile.add_argument("--category-weights", help="기존8유형 순서의 정수비율 CSV, 합100")
    profile.add_argument("--difficulty-weights", help="하/중/상 정수비율 CSV, 합100")
    profile.add_argument("--focus-tags", help="검증 목표 태그 CSV; 문항 태그 승인 아님")
    profile.add_argument("--pool-data", help="명시적인 로컬 Corpus/candidate/source-record JSON")
    from .exam_commands import register_exam_commands

    register_exam_commands(sub)
    from .lab_io_commands import register_io_commands

    register_io_commands(sub)
    from .trace_commands import register_trace_commands

    register_trace_commands(sub)
    from .improvement_commands import register_improvement_commands

    register_improvement_commands(sub)
    from .policy_commands import register_policy_commands

    register_policy_commands(sub)
    from .competition_commands import register_competition_commands

    register_competition_commands(sub)
    from .real_trace_commands import register_real_trace_commands

    register_real_trace_commands(sub)
    return p


def _run_id() -> str:
    from datetime import datetime

    return "lab-" + datetime.now().strftime("%Y%m%d-%H%M%S")


def _existing_dir(run_id: str):
    out = run_dir_for(find_repo_root(), None, run_id)
    if not (out / "state.sqlite").exists():
        raise ConfigError(f"run 을 찾을 수 없음: {run_id}")
    if is_legacy_run(out):
        raise LegacyRunError("legacy_schema")
    return out


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        from .competition_commands import COMPETITION_COMMANDS, run_competition_command
        from .exam_commands import COMMANDS, run_exam_command
        from .improvement_commands import IMPROVEMENT_COMMANDS, run_improvement_command
        from .lab_io_commands import IO_COMMANDS, run_io_command
        from .policy_commands import POLICY_COMMANDS, run_policy_command
        from .real_trace_commands import COMMANDS as REAL_TRACE_COMMANDS
        from .real_trace_commands import run as run_real_trace
        from .trace_commands import TRACE_COMMANDS, run_trace_command

        if args.cmd in REAL_TRACE_COMMANDS:
            return run_real_trace(args)
        if args.cmd in COMPETITION_COMMANDS:
            return run_competition_command(args)
        if args.cmd in POLICY_COMMANDS:
            return run_policy_command(args)
        if args.cmd in IMPROVEMENT_COMMANDS:
            return run_improvement_command(args)
        if args.cmd in TRACE_COMMANDS:
            return run_trace_command(args)
        if args.cmd in IO_COMMANDS:
            return run_io_command(args)
        if args.cmd in COMMANDS:
            return run_exam_command(args)
        if args.cmd == "profile-preview":
            from pathlib import Path

            from .exam_profiles import load_profile_registry, preview_profile
            from .profile_pool import load_profile_pool

            try:
                registry = load_profile_registry(Path(args.profiles_config))

                def csv_weights(value):
                    return (
                        None if value is None else tuple(int(v.strip()) for v in value.split(","))
                    )

                if args.difficulty_weights is not None and args.difficulty != "mixed":
                    raise ValueError("difficulty_weights_require_mixed")
                n = (
                    resolve_questions(Mode(args.mode), args.questions)
                    if args.mode
                    else args.questions
                )
                selected = registry.select(
                    args.profile,
                    question_count=n,
                    seed=args.seed,
                    category_weights=csv_weights(args.category_weights),
                    difficulty_weights=csv_weights(args.difficulty_weights),
                    focus_tags=None
                    if args.focus_tags is None
                    else tuple(v.strip() for v in args.focus_tags.split(",") if v.strip()),
                )
                corpus, candidates, records = (
                    load_profile_pool(Path(args.pool_data)) if args.pool_data else (None, (), ())
                )
                result = preview_profile(
                    registry,
                    selected,
                    difficulty=_DIFF[args.difficulty],
                    corpus=corpus,
                    candidates=candidates,
                    source_records=records,
                )
            except (ValueError, OSError) as exc:
                raise ConfigError("profile_configuration_or_pool_invalid") from exc
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return EXIT_OK
        if args.cmd == "run":
            mode = Mode(args.mode)
            n = resolve_questions(mode, args.questions)
            prof = {
                k: getattr(args, f"mock_{k}")
                for k in _MOCK_FLAGS
                if getattr(args, f"mock_{k}") is not None
            }
            mock = (
                MockProfile(**{**dict.fromkeys(_MOCK_FLAGS, 0), **prof}) if prof else MockProfile()
            )
            cfg = LabConfig(
                run_id=args.run_id or _run_id(),
                mode=mode,
                questions=n,
                difficulty=_DIFF[args.difficulty],
                repeat=args.repeat,
                seed=args.seed,
                adapter=args.adapter,
                reuse_exam=args.reuse_exam,
                token_budget=args.token_budget,
                max_retries=args.max_retries,
                mock=mock,
            )
            res = start_run(cfg, StopConditions(args.stop_after, args.max_consecutive_errors))
        elif args.cmd == "resume":
            res = resume_run(
                args.run_id,
                StopConditions(args.stop_after, args.max_consecutive_errors),
                approve_error_resume=args.approve_error_resume,
                allow_code_change=args.allow_code_change,
                policy_reason=args.policy_reason,
            )
        else:
            out = _existing_dir(args.run_id)
            if args.cmd == "export":
                if args.verify:
                    v = verify_export(out)
                    print(json.dumps(v, ensure_ascii=False))
                    return EXIT_OK if v["state"] == "complete" else EXIT_ERROR
                summ = export_all(out)
                print(f"산출물 갱신: {out}")
            else:
                store = Store(out)
                try:
                    summ = summarize(store)
                    summ["status"] = store.get_meta("status")
                finally:
                    store.close()
                summ["process_active"] = run_active(out)
                summ["export"] = verify_export(out)
            print(json.dumps(summ, ensure_ascii=False, indent=2))
            return EXIT_OK
    except (ConfigError, PathError) as e:
        print(f"설정 오류: {e}", file=sys.stderr)
        return EXIT_CONFIG
    except ResumePolicyError as e:
        print(f"재개 정책 오류: {e}", file=sys.stderr)
        return EXIT_POLICY
    except LegacyRunError:
        what = {"status": "상태 조회", "resume": "재개", "export": "Export"}.get(args.cmd, "처리")
        print(
            f"legacy run 오류: 현재 버전에서는 legacy(schema v1) run 의 {what}을(를) 지원하지 않습니다"
            f"(run: {getattr(args, 'run_id', '-')}). 기존 원본 산출물은 변경되지 않았습니다.",
            file=sys.stderr,
        )
        return EXIT_INTEGRITY
    except IntegrityError as e:
        print(f"무결성 오류(재개 차단): {e}", file=sys.stderr)
        return EXIT_INTEGRITY
    except LockedError as e:
        print(f"잠금 오류: {e}", file=sys.stderr)
        return EXIT_LOCKED
    except SystemRunError as e:
        print(f"시스템 오류: {e}", file=sys.stderr)
        return EXIT_SYSTEM
    except KeyboardInterrupt:
        print("중단됨(KeyboardInterrupt): 완료된 문항은 보존되었습니다", file=sys.stderr)
        return EXIT_INTERRUPTED
    print(
        f"[{res.run_id}] {res.status}"
        + (f" ({res.reason})" if res.reason else "")
        + f" → {res.out_dir}"
    )
    if res.status == "interrupted":
        return EXIT_INTERRUPTED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
