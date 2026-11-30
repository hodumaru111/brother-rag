"""Offline policy and approval inspection commands. Never starts a RAG run."""

from __future__ import annotations

import json
from pathlib import Path

from .config import find_repo_root
from .exam_freeze import write_new
from .execution_contracts import PreflightEvidence, preflight
from .paths import _no_links
from .policy_registry import PolicyRegistry, policy_sync_gate
from .trace_commands import _local_cache

POLICY_COMMANDS = ("policy-register", "policy-sync", "execution-preflight")


def register_policy_commands(sub):
    add = sub.add_parser("policy-register", help="검수 상태를 보존한 정책 버전 등록")
    add.add_argument("--file", required=True)
    add.add_argument("--registry", required=True)
    sync = sub.add_parser("policy-sync", help="제공된 출처 snapshot과 정책 비교; 온라인 확인 없음")
    check = sub.add_parser("execution-preflight", help="실행 없는 승인·정책·준비 조건 검사")
    for command in (sync, check):
        command.add_argument("--registry", required=True)
        command.add_argument("--policy-id", required=True)
        command.add_argument("--policy-version", required=True)
        command.add_argument("--observation", required=True)
        command.add_argument("--now", required=True)
        command.add_argument("--out", required=True)
    sync.add_argument("--scope", required=True)
    sync.add_argument("--synthetic", action="store_true")
    check.add_argument("--binding", required=True)
    check.add_argument("--approval")
    check.add_argument("--evidence", required=True)


def _json(path):
    p = Path(path)
    _no_links(p)
    if p.suffix != ".json":
        raise ValueError("local_json_required")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    return json.loads(p.read_bytes(), object_pairs_hook=unique)


def run_policy_command(args):
    try:
        root = find_repo_root()
        registry = PolicyRegistry(_local_cache(args.registry, root))
        if args.cmd == "policy-register":
            sha = registry.register(_json(args.file))
            print(json.dumps({"status": "REGISTERED", "file_sha256": sha}))
            return 0
        policy = registry.read(args.policy_id, args.policy_version)
        observation = _json(args.observation)
        if args.cmd == "policy-sync":
            result = policy_sync_gate(
                policy, observation, scope=args.scope, now=args.now, synthetic=args.synthetic
            )
        else:
            evidence = PreflightEvidence(**_json(args.evidence))
            result = preflight(
                _json(args.binding),
                policy,
                observation,
                _json(args.approval) if args.approval else None,
                evidence,
                now=args.now,
            )
        write_new(_local_cache(args.out, root), result)
        print(
            json.dumps(
                {"status": result.get("state", "PREFLIGHT_RECORDED"), "execution_ready": False}
            )
        )
        return 0
    except (ValueError, OSError, TypeError, KeyError):
        # No raw exception or unknown JSON value may leak a credential.
        print(json.dumps({"error": "invalid_or_conflicting_policy_approval_contract"}))
        return 2
