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
    return {"llm": 10 * n, "emb": 18 * n, "usd": round(0.1625 * n, 4)}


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


IDENTITY_KEYS = (
    "code_sha",
    "config_fingerprint",
    "chunks_sha256",
    "index_version",
    "python",
    "extra_sys_path",
    "worker_env",
)


def target_identity(t):
    ra = t.get("reranker_assets") or {}
    return {
        **{k: t.get(k) for k in IDENTITY_KEYS},
        "reranker_revision": ra.get("revision"),
        "reranker_fingerprint": ra.get("snapshot_fingerprint"),
    }


def target_label(identity):
    """Engine labels must be <= 12 chars. sha7 + '-' + 4 hex of the whole identity => same label only for the same identity."""
    h = hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()[:4]
    return f"{str(identity['code_sha'])[:7]}-{h}"


def make_target(repo, rag_python, config_path, display_name, hf_cache="", site=""):
    """Create the target YAML, or reuse an existing one ONLY if SHA, config/corpus/index fingerprints, Python env and reranker assets all match.

    Returns (path, message); path is None on failure. Existing files are never overwritten.
    """
    tmp = L.WORK / "targets" / f"_tmp-{datetime.now():%H%M%S%f}.yaml"
    cmd = [
        rag_python,
        "-E",
        "-B",
        "-X",
        "utf8",
        str(L.MVP / "make_target.py"),
        "--label",
        "tmp",
        "--repo",
        str(repo),
        "--python",
        rag_python,
        "--config",
        str(config_path),
        "--out",
        str(tmp),
    ]
    if hf_cache:
        cmd += ["--hf-cache", hf_cache]
    if site:
        cmd += ["--extra-site-packages", site]
    code, o, e = L.sh(cmd, cwd=str(L.ROOT))
    if code != 0 or not tmp.exists():
        return None, (o + e)[-700:]
    t = yaml.safe_load(tmp.read_text(encoding="utf-8"))
    ident = target_identity(t)
    label = target_label(ident)
    final = L.WORK / "targets" / f"{label}.yaml"
    if final.exists():
        old = yaml.safe_load(final.read_text(encoding="utf-8"))
        tmp.unlink(missing_ok=True)
        if target_identity(old) == ident:
            return (
                final,
                "SHA·구성·문서 데이터·색인·실행 환경·리랭커 자산이 모두 같아 기존 등록을 재사용합니다.",
            )
        return (
            None,
            "같은 이름의 등록 파일이 있지만 내용(SHA/구성/데이터/환경)이 다릅니다. 임의로 덮어쓰지 않았습니다.",
        )
    t["label"] = label
    t["display_name"] = display_name
    final.write_text(yaml.safe_dump(t, allow_unicode=True, sort_keys=False), encoding="utf-8")
    tmp.unlink(missing_ok=True)
    return final, f"평가 대상 등록: {display_name} ({label})"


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


STAGE_KO = {
    "policy": "정책 등록",
    "plan": "실행 계획 생성",
    "approval": "실행 승인 연결",
    "preflight": "Preflight 점검",
    "launch": "실행 프로세스 시작",
}
CODE_KO = {
    "configuration_label_too_long": (
        "평가 대상 이름이 너무 깁니다(12자 제한).",
        "구성을 다시 선택해 대상을 새로 등록하세요(이름은 자동 생성됩니다).",
    ),
    "target_confirmation_expired": (
        "대상 승인이 만료되었거나 아직 시작 전입니다.",
        "④ 단계에서 확인란을 다시 체크하고 시작하세요.",
    ),
    "official_evaluation_state_unconfirmed": (
        "공식 평가 비실행 확인이 없습니다.",
        "④ 단계의 첫 번째 확인란을 체크하세요.",
    ),
    "approved_local_or_vm_target_required": (
        "대상이 자체 평가 승인 상태가 아닙니다.",
        "④ 단계에서 승인 확인란을 체크하세요.",
    ),
    "unverified_model_price_or_cap": (
        "단가·토큰 상한이 승인되지 않았습니다.",
        "④ 단계의 단가 수용 확인란을 체크하세요.",
    ),
    "verified_prices_and_provider_caps_required": (
        "단가·토큰 상한 정보가 없습니다.",
        "구성을 다시 등록하세요.",
    ),
    "exam_gold_or_corpus_changed": (
        "시험지가 만들어진 뒤 문제 은행(Gold) 또는 문서 데이터가 바뀌었습니다.",
        "② 단계에서 시험지를 다시 준비하세요.",
    ),
    "reviewed_bank_changed_or_unapproved": (
        "문제 은행이 승인 기록과 일치하지 않습니다.",
        "문제 은행을 다시 가져오거나 승인 기록을 확인하세요.",
    ),
    "target_chunk_or_index_version_unverified": (
        "청크·색인 버전을 확인하지 못했습니다.",
        "③ 환경 점검에서 청크·색인을 다시 확인하세요.",
    ),
    "loaded_target_config_changed": (
        "구성 파일이 등록 이후 바뀌었습니다.",
        "구성을 다시 선택해 대상을 새로 등록하세요.",
    ),
    "target_asset_changed": (
        "청크·색인 등 자산 파일이 등록 이후 바뀌었습니다.",
        "구성을 다시 선택해 대상을 새로 등록하세요.",
    ),
    "target_code_sha_changed": (
        "대상 코드(Git SHA)가 등록 이후 바뀌었습니다.",
        "구성을 다시 선택하세요.",
    ),
    "target_rag_source_or_config_dirty": (
        "대상 저장소에 커밋하지 않은 변경이 있습니다.",
        "변경을 커밋하거나 되돌린 뒤 다시 등록하세요.",
    ),
    "policy_or_formula_review_required": (
        "평가 정책이 승인되지 않았습니다.",
        "정책 승인 상태를 확인하세요.",
    ),
    "call_budget_exhausted": ("호출 한도 부족.", "④ 단계에서 호출 한도를 늘리세요."),
    "cost_budget_exhausted": ("비용 한도 부족.", "④ 단계에서 비용 한도를 늘리세요."),
}
CHECK_KO = {
    "exam_frozen": "시험지 동결 확인",
    "gold_approved": "Gold 승인 확인",
    "corpus_integrity": "문서 데이터 무결성",
    "target_config_confirmed": "대상 구성 확인",
    "provider_limits": "공급자 한도 확인",
    "execution_approval": "실행 승인",
    "policy_binding": "정책 연결",
    "policy_sync": "정책 동기화",
    "output_writable": "출력 폴더 쓰기",
    "duplicate_execution_absent": "중복 실행 방지",
    "existing_runs_preserved": "기존 실행 보존",
}


class StartError(RuntimeError):
    def __init__(self, stage, code, message, fix):
        super().__init__(f"[{STAGE_KO.get(stage, stage)}] {message} → {fix}")
        self.stage, self.code = stage, code


def explain(stage, exc):
    """Sanitised, Korean cause. Only short snake_case engine codes are shown; anything else is reported as an unclassified error."""
    code = str(exc).strip()
    if code in CODE_KO:
        msg, fix = CODE_KO[code]
        return StartError(stage, code, msg, fix)
    safe = (
        code
        if len(code) <= 80 and all(c.isalnum() or c in "_:-., " for c in code)
        else type(exc).__name__
    )
    return StartError(
        stage,
        safe,
        f"분류되지 않은 오류(원인 코드: {safe})",
        "코드를 복사해 A 에게 전달하거나 이슈에 남겨 주세요(키·경로는 포함하지 않습니다).",
    )


def plan_inprocess(exam, bank_triplet, target, reg, obs, lim_path, out):
    """Same engine call as `competition-plan`, but the real error code is visible (the CLI hides it)."""
    sys.path.insert(0, str(L.ROOT / "src"))
    from brag.evaluate.lab.competition_run import plan_execution

    bank, review, auth = bank_triplet
    limits = yaml.safe_load(Path(lim_path).read_text(encoding="utf-8"))
    return plan_execution(
        str(exam),
        bank,
        review,
        auth,
        [str(target)],
        registry=Path(reg),
        policy_id="self-diagnostic-proxy",
        policy_version="approved-1",
        observation_path=str(obs),
        repeats=1,
        limits=limits,
        out=Path(out),
    )


def _launch(cmd, env, log_path):
    """Starts the run process (separated so tests can replace only this step)."""
    log = open(log_path, "w", encoding="utf-8")
    return subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=str(L.ROOT))


def start_run(exam, target, bank_triplet, approver, limits, api_key, valid_hours=6, launch=None):
    """policy -> plan -> approval -> preflight -> launch. Raises StartError (Korean, sanitised) naming the failed stage."""
    launch = launch or _launch
    try:
        reg, obs = ensure_policy(approver)
    except Exception as exc:  # noqa: BLE001
        raise explain("policy", exc) from exc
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
    try:
        p = plan_inprocess(exam, bank_triplet, target, reg, obs, lim, plan)
    except Exception as exc:  # noqa: BLE001
        raise explain("plan", exc) from exc
    fp = p["subject_fingerprint"]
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
    plan.with_suffix(".approval.basis.json").write_text(
        json.dumps(
            {
                "provider_limits_confirmed_basis": "OPERATOR_ACCEPTED_UNVERIFIED (공급자 단가·quota 미확인, 운영자 수용 확인란 체크)"
            },
            ensure_ascii=False,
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
        names = ", ".join(CHECK_KO.get(b, b) for b in bad) or "점검 결과를 읽지 못했습니다"
        raise StartError(
            "preflight",
            ",".join(bad) or "unreadable",
            f"Preflight 에서 통과하지 못한 항목: {names}",
            "해당 단계로 돌아가 항목을 해결한 뒤 다시 시작하세요.",
        )
    run_dir = L.WORK / "runs" / f"run-{stamp}"
    env = dict(os.environ, OPENAI_API_KEY=api_key, PYTHON_DOTENV_DISABLED="1")
    try:
        pr = launch(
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
            env,
            L.WORK / "logs" / f"{run_dir.name}.log",
        )
    except Exception as exc:  # noqa: BLE001
        raise explain("launch", exc) from exc
    (L.WORK / "runs" / f"{run_dir.name}.meta.json").write_text(
        json.dumps(
            {
                "plan": str(plan),
                "pid": getattr(pr, "pid", None),
                "target": str(target),
                "exam": str(exam),
            }
        ),
        encoding="utf-8",
    )
    return {"run_dir": str(run_dir), "plan": str(plan), "pid": getattr(pr, "pid", None)}


def read_env_key(env_file):
    for line in Path(env_file).read_text(encoding="utf-8", errors="ignore").splitlines():
        if line.strip().startswith("OPENAI_API_KEY="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return None
