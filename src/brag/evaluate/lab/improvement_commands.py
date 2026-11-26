"""Local priority/handoff/plan Export. Never executes a reevaluation."""

from __future__ import annotations

import csv
import hashlib
import io
import json
from pathlib import Path

from .config import find_repo_root
from .corpus import digest
from .exam_profiles import load_profile_registry
from .export import _cell
from .improvement import load_priority_policy, owner_handoffs, prioritize
from .materials import load_import_policy
from .paths import _no_links
from .profile_pool import load_profile_pool
from .reevaluation import comparison_readiness, reevaluation_plans
from .trace_commands import _corpus, _local_cache, read_analysis_report, read_registration

IMPROVEMENT_COMMANDS = ("improvement-build", "improvement-show", "improvement-plan")


def register_improvement_commands(sub):
    build = sub.add_parser("improvement-build", help="진단 산출물 기반 우선순위/담당영역/증빙 요청")
    build.add_argument("--analysis", required=True)
    build.add_argument("--priority-policy", required=True)
    build.add_argument("--out", required=True)
    show = sub.add_parser("improvement-show", help="저장된 개선 목록/검수 요청 조회")
    show.add_argument("--report", required=True)
    show.add_argument("--owner", choices=("A", "B", "C", "A/B", "B/C", "REVIEW_REQUIRED"))
    show.add_argument("--requests", action="store_true")
    plan = sub.add_parser("improvement-plan", help="실행하지 않는 재평가 계획 생성")
    plan.add_argument("--report", required=True)
    plan.add_argument("--profiles-config", required=True)
    plan.add_argument("--pool-data")
    plan.add_argument("--questions", type=int)
    plan.add_argument("--out", required=True)
    plan.add_argument("--left")
    plan.add_argument("--right")
    plan.add_argument("--policy")
    plan.add_argument("--axis", choices=("repeat", "chunking", "retrieval", "rerank", "generation"))
    plan.add_argument("--k")
    plan.add_argument("--corpus-manifest")
    plan.add_argument("--corpus-sha")
    plan.add_argument("--round-a", type=int)
    plan.add_argument("--round-b", type=int)


def export_improvement(report, out, *, source_manifest):
    _no_links(out)
    out.mkdir(parents=True, exist_ok=False)
    _no_links(out)
    handoffs = owner_handoffs(report)
    requests = [r for i in report["items"] for r in i["evidence_requests"]]
    markdown = [
        "# 담당 영역별 개선 검토",
        "",
        "개인 책임 판정·개선 효과 보장이 아니며 실제 변경 권한을 부여하지 않는다.",
    ]
    for owner, items in handoffs.items():
        markdown += [
            "",
            f"## {owner}",
            "",
            "|ID|원인|우선순위|관측 오류/분모|검토 방향|",
            "|---|---|---|---|---|",
        ]
        for i in items:
            markdown.append(
                f"|{i['improvement_id']}|{i['error_category']}|{i['priority']}|{i['confirmed_affected_items']}/{i['error_rate_denominator']}|{i['recommended_action']}|"
            )
    queue = ["# 추가 검수·증빙 요청", "", "운영·공식 비공개 자료를 수집하지 않는다."]
    for r in requests:
        queue.append(
            f"- {r['improvement_id']} / {r['status']} / {r['suggested_owner']}: {r['required_material']}"
        )
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow(
        ["id", "priority", "queue", "cause", "owner", "confirmed", "denominator", "confirmed_rate"]
    )
    for i in report["items"]:
        writer.writerow(
            [
                _cell(v)
                for v in (
                    i["improvement_id"],
                    i["priority"],
                    i["work_queue"],
                    i["error_category"],
                    i["suggested_owner"],
                    i["confirmed_affected_items"],
                    i["error_rate_denominator"],
                    i["confirmed_error_rate"],
                )
            ]
        )
    files = {
        "improvement_report.json": json.dumps(report, ensure_ascii=False, indent=2),
        "IMPROVEMENT_PRIORITY_RESULTS.jsonl": "".join(
            json.dumps(i, ensure_ascii=False) + "\n" for i in report["items"]
        ),
        "OWNER_HANDOFF_REPORT.md": "\n".join(markdown) + "\n",
        "EVIDENCE_REQUEST_QUEUE.md": "\n".join(queue) + "\n",
        "evidence_requests.json": json.dumps(requests, ensure_ascii=False, indent=2),
        "priorities.csv": buf.getvalue(),
    }
    manifest = {
        "format": "lab-improvement-export-1",
        "state": "in_progress",
        "source_manifest_sha256": digest(source_manifest),
        "files": {},
    }
    (out / "improvement_manifest.json").write_text(json.dumps(manifest), "utf-8")
    for name, text in files.items():
        (out / name).write_text(text, "utf-8")
        manifest["files"][name] = hashlib.sha256((out / name).read_bytes()).hexdigest()
    manifest["state"] = "complete"
    (out / "improvement_manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
    return manifest


def read_improvement(report_dir):
    _no_links(report_dir)
    m = json.loads((report_dir / "improvement_manifest.json").read_text("utf-8"))
    if m.get("format") != "lab-improvement-export-1" or m.get("state") != "complete":
        raise ValueError("incomplete_improvement")
    allowed = {
        "improvement_report.json",
        "IMPROVEMENT_PRIORITY_RESULTS.jsonl",
        "OWNER_HANDOFF_REPORT.md",
        "EVIDENCE_REQUEST_QUEUE.md",
        "evidence_requests.json",
        "priorities.csv",
    }
    if set(m["files"]) != allowed:
        raise ValueError("improvement_export_scope")
    data = {}
    for name, sha in m["files"].items():
        _no_links(report_dir / name)
        raw = (report_dir / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError("improvement_export_changed")
        data[name] = raw
    return m, json.loads(data["improvement_report.json"])


def export_plan(plan, out):
    _no_links(out)
    out.mkdir(parents=True, exist_ok=False)
    _no_links(out)
    raw = json.dumps(plan, ensure_ascii=False, indent=2)
    (out / "REEVALUATION_PLAN.json").write_text(raw, "utf-8")
    manifest = {
        "format": "lab-reevaluation-export-1",
        "state": "complete",
        "files": {
            "REEVALUATION_PLAN.json": hashlib.sha256(
                (out / "REEVALUATION_PLAN.json").read_bytes()
            ).hexdigest()
        },
        "evaluation_executed": False,
    }
    (out / "plan_manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
    return manifest


def run_improvement_command(args):
    try:
        root = find_repo_root()
        if args.cmd == "improvement-build":
            source, rows, _summary = read_analysis_report(_local_cache(args.analysis, root))
            report = prioritize(rows, load_priority_policy(Path(args.priority_policy)))
            result = export_improvement(
                report, _local_cache(args.out, root), source_manifest=source
            )
        elif args.cmd == "improvement-show":
            _m, report = read_improvement(_local_cache(args.report, root))
            if args.requests:
                result = [r for i in report["items"] for r in i["evidence_requests"]]
            elif args.owner:
                result = owner_handoffs(report).get(args.owner, [])
            else:
                result = {
                    "items": len(report["items"]),
                    "priorities": [
                        {
                            "id": i["improvement_id"],
                            "priority": i["priority"],
                            "cause": i["error_category"],
                            "owner": i["suggested_owner"],
                        }
                        for i in report["items"]
                    ],
                }
        else:
            _m, report = read_improvement(_local_cache(args.report, root))
            registry = load_profile_registry(Path(args.profiles_config))
            corpus, pool, records = (
                (None, (), ()) if not args.pool_data else load_profile_pool(Path(args.pool_data))
            )
            comparison = None
            if any((args.left, args.right, args.policy, args.axis, args.k)):
                if not all((args.left, args.right, args.policy, args.axis, args.k)):
                    raise ValueError("complete_comparison_inputs_required")
                policy = load_import_policy(Path(args.policy))
                left = read_registration(
                    _local_cache(args.left, root), policy, corpus=_corpus(args)
                )
                right = read_registration(
                    _local_cache(args.right, root), policy, corpus=_corpus(args)
                )
                comparison = comparison_readiness(
                    left,
                    right,
                    axis=args.axis,
                    ks=tuple(int(v) for v in args.k.split(",")),
                    round_left=args.round_a,
                    round_right=args.round_b,
                )
            plan = reevaluation_plans(
                report,
                registry,
                candidates=pool,
                corpus=corpus,
                source_records=records,
                questions=args.questions,
                comparison=comparison,
            )
            result = export_plan(plan, _local_cache(args.out, root))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print("improvement_error:" + type(exc).__name__)
        return 2
