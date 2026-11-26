"""Local synthetic fixture commands; never authorizes real Gold or live adapters."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import ConfigError, find_repo_root
from .contracts import Difficulty
from .exam_freeze import (
    approve_fixture,
    build_fixture,
    exam_reference,
    freeze_fixture,
    read_pinned,
    verify_frozen,
    write_new,
)
from .exam_profiles import load_profile_registry, preview_profile
from .export import ExportNotConsumable
from .frozen_provider import read_frozen_export, run_frozen
from .profile_pool import load_profile_pool

COMMANDS = {
    "candidate-import",
    "review-list",
    "fixture-build",
    "fixture-review",
    "exam-can-freeze",
    "exam-freeze",
    "exam-show",
    "exam-verify",
    "exam-mock-run",
    "exam-export-verify",
}


def register_exam_commands(sub) -> None:
    intake = sub.add_parser("candidate-import", help="사용자 자체 후보 등록; 실행/승인 없음")
    for option in ("file", "sha", "source-id", "out"):
        intake.add_argument("--" + option, required=True)
    intake.add_argument("--expected-count", type=int)
    listing = sub.add_parser("review-list", help="후보 검수 조회; 실제 승인 없음")
    listing.add_argument("--pool-data", required=True)
    for name in ("fixture-build", "exam-can-freeze"):
        p = sub.add_parser(name)
        p.add_argument("--profiles-config", required=True)
        p.add_argument("--profile", default="balanced")
        p.add_argument("--questions", type=int)
        p.add_argument("--seed", type=int)
        p.add_argument("--difficulty", choices=["low", "mid", "high", "mixed"], default="mixed")
        p.add_argument("--category-weights")
        p.add_argument("--difficulty-weights")
        p.add_argument("--clear-focus-tags", action="store_true")
        if name == "fixture-build":
            p.add_argument("--exam-id", required=True)
            p.add_argument("--exam-version", required=True)
            p.add_argument("--out", required=True)
        else:
            p.add_argument("--pool-data", required=True)
    review = sub.add_parser("fixture-review", help="정책/hash가 지정된 합성 fixture 검수만")
    for option in ("fixture", "fixture-sha", "policy", "policy-sha", "reviewer", "reason", "out"):
        review.add_argument("--" + option, required=True)
    freeze = sub.add_parser("exam-freeze")
    for option in ("fixture", "fixture-sha", "review", "review-sha", "out"):
        freeze.add_argument("--" + option, required=True)
    freeze.add_argument("--against", action="append", default=[], help="회귀 동결파일|SHA")
    for name in ("exam-show", "exam-verify", "exam-mock-run"):
        p = sub.add_parser(name)
        p.add_argument("--exam", required=True)
        p.add_argument("--sha", required=True)
        p.add_argument(
            "--use-kind",
            default="REPLAY",
            choices=["NEW", "REGRESSION", "REPLAY", "MIXED", "WEAKNESS"],
        )
        if name == "exam-mock-run":
            p.add_argument("--run-id", required=True)
            p.add_argument("--stop-after", type=int)
    p = sub.add_parser("exam-export-verify")
    p.add_argument("--run-id", required=True)


def _profile(args):
    registry = load_profile_registry(Path(args.profiles_config))

    def parse(v):
        return None if v is None else tuple(int(x.strip()) for x in v.split(","))

    if args.difficulty_weights is not None and args.difficulty != "mixed":
        raise ConfigError("difficulty_weights_require_mixed")
    p = registry.select(
        args.profile,
        question_count=args.questions,
        seed=args.seed,
        category_weights=parse(args.category_weights),
        difficulty_weights=parse(args.difficulty_weights),
        focus_tags=() if args.clear_focus_tags else None,
    )
    return registry, p, Difficulty[args.difficulty.upper()]


def run_exam_command(args) -> int:
    try:
        if args.cmd == "candidate-import":
            from collections import Counter
            from dataclasses import asdict

            from .candidate_import import import_drafts

            items = import_drafts(
                Path(args.file),
                expected_sha256=args.sha,
                source_id=args.source_id,
                expected_count=args.expected_count,
            )
            value = {
                "source_path": args.file,
                "source_sha256": args.sha,
                "candidates": [asdict(item) for item in items],
                "categories": dict(Counter(item.proposed_category for item in items)),
                "gold_approved": 0,
                "execution_status": "BLOCKED_UNAPPROVED",
            }
            sha = write_new(Path(args.out), value)
            result = {
                "path": args.out,
                "sha256": sha,
                "count": len(items),
                "categories": value["categories"],
                "gold_approved": 0,
            }
        elif args.cmd == "review-list":
            from .candidate_validation import validate_candidate

            corpus, items, records = load_profile_pool(Path(args.pool_data))
            result = {
                "real_approval_enabled": False,
                "candidates": [
                    {
                        "qid": c.question.qid,
                        "question": c.question.question,
                        "expected_answer": c.sidecar.expected_answer,
                        "question_fingerprint": c.sidecar.question_sha256,
                        "gold_fingerprint": c.sidecar.subject_sha256,
                        "status": c.sidecar.status,
                        "automatic_status": validate_candidate(c, corpus, records).automatic_status,
                    }
                    for c in items
                ],
            }
        elif args.cmd in {"fixture-build", "exam-can-freeze"}:
            registry, p, difficulty = _profile(args)
            if args.cmd == "fixture-build":
                fixture = build_fixture(
                    p, difficulty, exam_id=args.exam_id, exam_version=args.exam_version
                )
                sha = write_new(Path(args.out), fixture)
                result = {
                    "path": args.out,
                    "file_sha256": sha,
                    "corpus_fingerprint": fixture["corpus_fingerprint"],
                    "scope": fixture["scope"],
                    "state": "DRAFT",
                }
            else:
                corpus, items, records = load_profile_pool(Path(args.pool_data))
                result = preview_profile(
                    registry,
                    p,
                    difficulty=difficulty,
                    corpus=corpus,
                    candidates=items,
                    source_records=records,
                )
        elif args.cmd == "fixture-review":
            fixture, _ = read_pinned(Path(args.fixture), args.fixture_sha)
            policy, _ = read_pinned(Path(args.policy), args.policy_sha)
            record = approve_fixture(
                fixture,
                policy,
                reviewer=args.reviewer,
                reason=args.reason,
                timestamp=datetime.now(timezone(timedelta(hours=9))).isoformat(),
            )
            sha = write_new(Path(args.out), record)
            result = {
                "path": args.out,
                "file_sha256": sha,
                "scope": record["scope"],
                "test_only_approved_items": len(record["records"]),
            }
        elif args.cmd == "exam-freeze":
            fixture, _ = read_pinned(Path(args.fixture), args.fixture_sha)
            review, _ = read_pinned(Path(args.review), args.review_sha)
            previous = []
            for ref in args.against:
                path, sha = ref.rsplit("|", 1)
                value, _ = read_pinned(Path(path), sha)
                verify_frozen(value)
                previous.append(value)
            value = freeze_fixture(
                fixture,
                review,
                review_file_sha256=args.review_sha,
                regression_exams=tuple(previous),
            )
            sha = write_new(Path(args.out), value)
            result = {
                "path": args.out,
                "file_sha256": sha,
                "exam_sha256": value["exam_sha256"],
                "gold_sha256": value["gold_sha256"],
                "state": "FROZEN",
                "scope": value["scope"],
            }
        elif args.cmd in {"exam-show", "exam-verify", "exam-mock-run"}:
            result = exam_reference(Path(args.exam), args.sha, args.use_kind)
            if args.cmd == "exam-mock-run":
                from .config import StopConditions

                execution = run_frozen(
                    Path(args.exam),
                    args.sha,
                    run_id=args.run_id,
                    stop=StopConditions(stop_after=args.stop_after),
                    emit=lambda _: None,
                    use_kind=args.use_kind,
                )
                result.update(
                    run_id=execution.run_id, status=execution.status, out_dir=str(execution.out_dir)
                )
        else:
            from .paths import run_dir_for

            out = run_dir_for(find_repo_root(), None, args.run_id)
            read_frozen_export(out)
            result = {"run_id": args.run_id, "verified_frozen_export": True}
    except (ValueError, OSError, KeyError, TypeError, ExportNotConsumable) as exc:
        raise ConfigError("exam_management_invalid: " + str(exc)) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
