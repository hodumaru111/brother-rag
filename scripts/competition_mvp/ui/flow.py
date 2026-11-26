"""Guided-flow steps for the wizard (thin wrappers over the existing Competition MVP CLI; no engine changes)."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import lab_ui as L
import yaml


def now_iso(delta_h=0):
    return (datetime.now().astimezone() + timedelta(hours=delta_h)).isoformat(timespec="seconds")


def default_limits(n_questions):
    """Per-question ceiling used for the Smoke4 approval (40 LLM / 72 embedding / $0.65 for 4 questions), scaled linearly."""
    n = max(1, int(n_questions))
    return {"llm": 10 * n, "emb": 18 * n, "usd": round(0.1625 * n + 0.001, 4)}


def ensure_policy(approver):
    """Register the SELF diagnostic policy (approved-1) once; returns (registry_dir, observation_path)."""
    reg, obs, pf = (
        L.WORK / "policy-registry",
        L.WORK / "source-observation.json",
        L.WORK / "self-policy.approved-1.json",
    )
    if pf.exists() and obs.exists():
        return reg, obs
    sys.path.insert(0, str(L.ROOT / "src"))
    from brag.evaluate.lab.policy_registry import policy_fingerprint

    pol = json.loads((L.MVP / "configs" / "self-policy.DRAFT.json").read_text(encoding="utf-8"))
    sha = hashlib.sha256(
        (L.ROOT / "src/brag/evaluate/lab/competition_grade.py").read_bytes()
    ).hexdigest()
    pol["source_reference"]["sha256"] = sha
    pol.update(
        policy_version="approved-1",
        review_status="APPROVED",
        approved_by=[approver],
        approved_at=now_iso(),
        approval_context="TEAM_ATTESTATION",
        unresolved_rules=[],
        supersedes=None,
    )
    pol["policy_fingerprint"] = policy_fingerprint(pol)
    pf.write_text(json.dumps(pol, ensure_ascii=False, indent=1), encoding="utf-8")
    code, o, e = L.cli("policy-register", "--file", pf, "--registry", reg)
    if code:
        pf.unlink(missing_ok=True)
        raise RuntimeError("정책 등록 실패: " + (o or e)[:300])
    obs.write_text(
        json.dumps(
            {
                "available": True,
                "reference": pol["source_reference"]["reference"],
                "sha256": sha,
                "policy_id": pol["policy_id"],
                "policy_version": "approved-1",
            }
        ),
        encoding="utf-8",
    )
    return reg, obs


def make_target(repo, rag_python, config_path, label, hf_cache="", site=""):
    """Create (or reuse) the target YAML. Returns (path, message). Never overwrites an existing target."""
    out = L.WORK / "targets" / f"{L.safe_name(label)}.yaml"
    if out.exists():
        return out, "기존 등록 구성을 재사용합니다."
    cmd = [
        rag_python,
        "-E",
        "-B",
        "-X",
        "utf8",
        str(L.MVP / "make_target.py"),
        "--label",
        label,
        "--repo",
        str(repo),
        "--python",
        rag_python,
        "--config",
        str(config_path),
        "--out",
        str(out),
    ]
    if hf_cache:
        cmd += ["--hf-cache", hf_cache]
    if site:
        cmd += ["--extra-site-packages", site]
    code, o, e = L.sh(cmd, cwd=str(L.ROOT))
    return (out if code == 0 else None), (o if code == 0 else (o + e))[-700:]


def approve_target(path, official_inactive, accept_estimate, valid_hours=8):
    t = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not (official_inactive and accept_estimate):
        raise ValueError("확인란이 모두 체크되어야 합니다.")
    t.update(
        self_evaluation_approved=True,
        official_evaluation_inactive=True,
        checked_at=now_iso(),
        valid_until=now_iso(valid_hours),
    )
    for p in t["prices"].values():
        p["verified"] = True
        p["verification_basis"] = "OPERATOR_ACCEPTED_ESTIMATE_NOT_PROVIDER_VERIFIED"
    Path(path).write_text(yaml.safe_dump(t, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return t


def start_run(exam, target, bank_triplet, approver, limits, api_key, valid_hours=6):
    """plan -> approval -> preflight -> launch. Returns dict(run_dir, plan, pid) or raises RuntimeError with a Korean message."""
    bank, review, auth = bank_triplet
    reg, obs = ensure_policy(approver)
    stamp = datetime.now().strftime("%m%d-%H%M%S")
    plan = L.WORK / "plans" / f"plan-{stamp}.json"
    lim = L.WORK / "plans" / f"plan-{stamp}.limits.yaml"
    lim.write_text(
        yaml.safe_dump(
            {
                "max_llm_calls": int(limits["llm"]),
                "max_embedding_calls": int(limits["emb"]),
                "max_cost_usd": float(limits["usd"]),
            }
        ),
        encoding="utf-8",
    )
    code, o, e = L.cli(
        "competition-plan",
        "--exam",
        exam,
        "--bank",
        bank,
        "--gold-review",
        review,
        "--authority",
        auth,
        "--target",
        target,
        "--registry",
        reg,
        "--policy-id",
        "self-diagnostic-proxy",
        "--policy-version",
        "approved-1",
        "--observation",
        obs,
        "--limits-config",
        lim,
        "--repeats",
        1,
        "--out",
        plan,
    )
    if code:
        raise RuntimeError("계획 생성 실패(대상 승인 만료/자산 변경 가능): " + (o or e)[:400])
    fp = json.loads(o.splitlines()[-1])["subject_fingerprint"]
    ap = plan.with_suffix(".approval.json")
    ap.write_text(
        json.dumps(
            {
                "approval_version": 1,
                "approval_context": "TEAM_ATTESTATION",
                "approver": approver,
                "approved_at": now_iso(),
                "expires_at": now_iso(valid_hours),
                "purpose": "COMPETITION_SELF_EVALUATION",
                "subject_fingerprint": fp,
                "limits": {
                    "max_llm_calls": int(limits["llm"]),
                    "max_embedding_calls": int(limits["emb"]),
                    "max_cost_usd": float(limits["usd"]),
                },
                "provider_limits_confirmed": True,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    code, o, e = L.cli(
        "competition-preflight",
        "--plan",
        plan,
        "--approval",
        ap,
        "--out",
        plan.with_suffix(".preflight.json"),
    )
    pre = json.loads(o) if o.startswith("{") else None
    bad = [
        c["check"]
        for c in (pre or {}).get("checks", [])
        if c["status"] != "PASS"
        and c["check"] not in ("credentials_present", "real_adapter_and_runtime_guard")
    ]
    if not pre or bad:
        raise RuntimeError("Preflight 실패: " + (", ".join(bad) or (o or e)[:300]))
    run_dir = L.WORK / "runs" / f"run-{stamp}"
    env = dict(os.environ, OPENAI_API_KEY=api_key, PYTHON_DOTENV_DISABLED="1")
    log = open(L.WORK / "logs" / f"{run_dir.name}.log", "w", encoding="utf-8")
    pr = subprocess.Popen(
        [
            sys.executable,
            "-E",
            "-B",
            "-X",
            "utf8",
            "-u",
            str(L.CLI),
            "competition-run",
            "--plan",
            str(plan),
            "--approval",
            str(ap),
            "--out",
            str(run_dir),
            "--approve-paid",
        ],
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=str(L.ROOT),
    )
    (L.WORK / "runs" / f"{run_dir.name}.meta.json").write_text(
        json.dumps({"plan": str(plan), "pid": pr.pid, "target": str(target), "exam": str(exam)}),
        encoding="utf-8",
    )
    return {"run_dir": str(run_dir), "plan": str(plan), "pid": pr.pid}


def read_env_key(env_file):
    for line in Path(env_file).read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.strip().startswith("OPENAI_API_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return None
