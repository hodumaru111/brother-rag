"""final_live 하네스의 실험 설정·계획·승인·리포트 보조 로직(순수 함수 위주, API 호출 없음).

흐름: build_setup → (dry-run: write_plan 만) / (execute: approval 검증 → Budget → 실행) → write_report_md.
final_live.main 이 이 모듈을 부른다. 하네스 시험이 `final_live` 이름(SETS·load_config·build_pipeline·Grader)을 패치하므로 그 의존은 주입한다.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import experiment_plan as ep
from .budget_guard import Budget, load_approval
from .eval_registry import set_state
from .llm_grade import GRADING_POLICY, SCHEMA_VERSION, prompt_sha256
from .run_resume import sha256_file

BROCHURE_PREFIX = "bro_"
LADDER_CAVEAT = (
    "E-03 사다리는 설정 그룹을 한 번에 하나씩 바꾸지만 그룹 사이 상호작용(couples)이 있을 수 있다. 단일 순서(순방향)나 역방향 한 가지의 결과만으로 "
    "개별 기술의 독립적인 인과효과를 확정하지 않는다. 순방향·역방향이 어긋나거나 결합 표시 그룹에서 효과가 보이면 결합 arm 을 후속 실험으로 기록한다. "
    "e03_v7_d1 은 D1 로 데이터를 통일한 비교 구성이며 Day-2 당시 실제 운영 V7 의 재현이 아니다."
)


def needs_brochure(item: Mapping[str, Any]) -> bool:
    return any(
        str(g.get("document_id", "")).startswith(BROCHURE_PREFIX)
        for g in item.get("gold_evidence") or []
    )


@dataclass
class Setup:
    arms: dict[str, ep.Arm]
    entries: list[ep.PlanEntry]
    arm_cfgs: dict[str, dict[str, Any]]
    items_by_set: dict[str, dict[str, dict]]
    estimate: dict[str, Any]
    preflight: dict[str, dict[str, Any]]
    plan_sha: str
    contract: dict[str, Any]
    excluded: dict[str, list[str]] = field(
        default_factory=dict
    )  # arm → 데이터에 근거가 없어 뺀 qid
    set_states: dict[str, dict[str, str]] = field(
        default_factory=dict
    )  # 평가셋 → 상태(DEV/DIAGNOSTIC …)·허용 표현


def grade_contract(model: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA_VERSION,
        "policy": GRADING_POLICY,
        "prompt_sha256": prompt_sha256(),
        "judge_model": model,
    }


def build_entries(
    arm_names: list[str],
    rows_by_set: Mapping[str, list[dict]],
    *,
    phase: str,
    screen_sets: str,
    draws: int | None,
    sample: Callable[[list[dict], int], list[dict]],
    arms: Mapping[str, ep.Arm],
    no_brochure: bool = False,
) -> tuple[list[ep.PlanEntry], dict[str, list[str]]]:
    """계획 항목 목록과, 근거 없는 데이터라 뺀 문항(arm 이 v7-page-data 를 요구하면 브로슈어 근거 문항 제외)."""
    entries: list[ep.PlanEntry] = []
    excluded: dict[str, list[str]] = {}
    for arm in arm_names:
        # 쪽 단위 V7 데이터는 브로슈어가 없어 그 근거 문항에 답할 수 없다 → 그 arm 은 자동 제외. no_brochure 면 모든 arm 을 같은 부분집합으로(짝지은 비교)
        skip_bro = no_brochure or "v7-page-data" in arms[arm].needs
        if phase == "screen":
            specs = [(n, int(k)) for n, k in (x.split(":") for x in screen_sets.split(","))]
            for name, k in specs:
                pool = [r for r in rows_by_set[name] if not (skip_bro and needs_brochure(r))]
                if skip_bro:
                    excluded.setdefault(arm, []).extend(
                        r["qid"] for r in rows_by_set[name] if needs_brochure(r)
                    )
                picked = sample(pool, k)
                entries.append(ep.PlanEntry(arm, name, tuple(r["qid"] for r in picked), 1))
        else:
            for name, rows in rows_by_set.items():
                pool = [r for r in rows if not (skip_bro and needs_brochure(r))]
                if skip_bro:
                    excluded.setdefault(arm, []).extend(r["qid"] for r in rows if needs_brochure(r))
                n_draws = draws if draws else (2 if name == "max30" else 1)
                for d in range(1, n_draws + 1):
                    entries.append(ep.PlanEntry(arm, name, tuple(r["qid"] for r in pool), d))
    return entries, excluded


def build_setup(
    *,
    arm_names: list[str],
    library: Mapping[str, ep.Arm],
    loader: Callable[[str], dict[str, Any]],
    rows_by_set: Mapping[str, list[dict]],
    sets_paths: Mapping[str, str],
    phase: str,
    screen_sets: str,
    draws: int | None,
    sample: Callable[[list[dict], int], list[dict]],
    out_dir: Path,
    asset_roots: list[Path],
    judge_model: str,
    timeout_mode: str,
    embedding_path: str = "meter",
    no_brochure: bool = False,
    profiles: Mapping[str, Mapping[str, Any]] | None = None,
) -> Setup:
    unknown = [n for n in arm_names if n not in library]
    if unknown:
        raise SystemExit(f"알 수 없는 arm: {unknown}. 사용 가능: {sorted(library)}")
    entries, excluded = build_entries(
        arm_names,
        rows_by_set,
        phase=phase,
        screen_sets=screen_sets,
        draws=draws,
        sample=sample,
        arms=library,
        no_brochure=no_brochure,
    )
    arms = {n: library[n] for n in arm_names}
    arm_cfgs = {n: ep.resolve_arm_config(arms[n], loader, asset_roots) for n in arm_names}
    items_by_set = {s: {r["qid"]: r for r in rows} for s, rows in rows_by_set.items()}
    estimate = ep.estimate_plan(entries, arm_cfgs, items_by_set, out_dir=out_dir, profiles=profiles)
    preflight = {n: ep.verify_inputs(arm_cfgs[n], arms[n].needs) for n in arm_names}
    contract = {
        "grade": grade_contract(judge_model),
        "timeout_mode": timeout_mode,
        "embedding_path": embedding_path,
        "no_brochure": no_brochure,
        "phase": phase,
        "draws": draws,
        # 승인이 실제 데이터 내용에 묶이도록 arm 별 자산 해시(청크·색인 전 파일·facts)를 계획 해시에 포함한다
        "assets": {n: r.get("assets_manifest_sha256") for n, r in preflight.items()},
    }
    set_sha = {s: sha256_file(Path(p)) for s, p in sets_paths.items() if s in rows_by_set}
    fps = {n: ep.arm_fingerprint(arms[n], loader) for n in arm_names}
    plan_sha = ep.plan_sha256(entries, fps, set_sha, contract)
    estimate["plan_sha256"] = plan_sha
    states = {n: set_state(n) for n in rows_by_set}
    return Setup(
        arms,
        entries,
        arm_cfgs,
        items_by_set,
        estimate,
        preflight,
        plan_sha,
        contract,
        excluded,
        states,
    )


def write_plan(out: Path, s: Setup, *, mode: str, name: str = "plan.json") -> Path:
    out.mkdir(parents=True, exist_ok=True)
    doc = {
        "mode": mode,
        "plan_sha256": s.plan_sha,
        "contract": s.contract,
        "arms": {
            n: {
                "group": a.group,
                "base_config": a.base_config,
                "overrides": dict(a.overrides),
                "pipe": dict(a.pipe),
                "changes": list(a.changes),
                "vs": a.vs,
                "couples": list(a.couples),
                "needs": list(a.needs),
                "fidelity": a.fidelity,
                "notes": a.notes,
                "excluded_qids": s.excluded.get(n, []),
            }
            for n, a in s.arms.items()
        },
        "preflight": s.preflight,
        "entries": [
            {"arm": e.arm, "set": e.set, "draw": e.draw, "n": len(e.qids), "qids": list(e.qids)}
            for e in s.entries
        ],
        "ladder_caveat": LADDER_CAVEAT,
        "set_states": s.set_states,
        "estimate": s.estimate,
        "note": "계획·추정만 — 유료 호출 0. 승인 기록은 이 plan_sha256 에 묶어야 한다(budget_guard.validate_approval)",
    }
    p = out / name
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return p


def preflight_problems(s: Setup) -> list[str]:
    return [f"{n}: {p}" for n, r in s.preflight.items() for p in r["problems"]]


def make_budget(approval: Mapping[str, Any], cfg: Mapping[str, Any], out: Path) -> Budget:
    """승인된 상한 + 설정의 단가로 Budget 을 만든다. 상태·원장은 out 에 남고 재개 시 누적된다."""
    model = cfg["generation"]["model"]
    price = (cfg.get("pricing") or {}).get("models", {}).get(model)
    if not price:
        raise SystemExit(f"설정 pricing.models 에 {model} 단가가 없어 비용 가드를 만들 수 없다")
    return Budget(
        max_chat_calls=int(approval["max_chat_calls"]),
        max_judge_calls=int(approval["max_judge_calls"]),
        max_embedding_calls=int(approval["max_embedding_calls"]),
        max_cost=float(approval["max_cost_usd"]),
        in_price=float(price["input"]),
        out_price=float(price["output"]),
        emb_price=float(approval["embedding_price_per_1m_usd"]),
        stop_file=out / "STOP.flag",
        state_path=out / "budget_state.json",
        ledger_path=out / "budget_ledger.jsonl",
    )


def require_approval(path: Path | None, s: Setup) -> dict:
    a, probs = load_approval(path, s.estimate | {"plan_sha256": s.plan_sha})
    probs = probs + preflight_problems(s)
    if probs:
        raise SystemExit("실행 거부(유료 호출 승인·사전 점검 미충족):\n - " + "\n - ".join(probs))
    assert a is not None
    return a


# ───────────────────────────── 리포트 ─────────────────────────────
def write_report_md(
    out: Path,
    reports: Mapping[str, Mapping[str, Any]],
    s: Setup | None,
    budget: Mapping[str, Any] | None,
    title: str = "실험 결과 리포트",
) -> Path:
    """arm×평가셋 결과표 + 무엇이 바뀌었는지 + 무결성 상태 + 사용량. 측정하지 않은 값은 만들지 않는다."""
    L = [f"# {title}", ""]
    L.append(
        "점수는 내부 대리 지표이며 공식 점수가 아니다. 상태가 COMPLETE_STRICT 가 아니면 정식 완료 점수로 인용하지 않는다."
    )
    L += [
        "",
        "| arm/평가셋 | 상태 | n | 회 | Answer | Evidence | Composite | 문항별 최저 | 부당거부 | 정상거부 | 거짓답 | tok/q | P95 s | Evidence 정책 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def f(v: Any, nd: int = 3) -> str:
        return "-" if v is None else f"{v:.{nd}f}"

    for key, r in sorted(reports.items()):
        if "integrity_error" in r:
            L.append(
                f"| {key} | **NOT_ISSUED** | | | | | | | | | | | | {r['integrity_error'][:80]} |"
            )
            continue
        t = r.get("tokens_per_q", {})
        L.append(
            f"| {key} | {r.get('score_status')} | {r.get('n')} | {r.get('runs')} | {f(r.get('answer_sem'))} | {f(r.get('evidence'))} | "
            f"{f(r.get('composite'), 1)} | {f(r.get('composite_min_of_runs'), 1)} | {f(r.get('unjust_refusal_per_run'), 1)} | "
            f"{f(r.get('normal_refusal_per_run'), 1)} | {f(r.get('false_answer_per_run'), 1)} | {f(t.get('total'), 0)} | "
            f"{f(r.get('p95_latency_s'), 1)} | {r.get('evidence_policy')} |"
        )
    if s is not None:
        L += [
            "",
            "## 평가셋 상태(일반화 주장 범위)",
            "| 평가셋 | 상태 | 허용되는 표현 |",
            "|---|---|---|",
        ]
        for n, st in s.set_states.items():
            L.append(f"| {n} | {st['state']} | {st['claim']} |")
        L += [
            "",
            f"> {LADDER_CAVEAT}",
            "",
            "## 구성(arm)별 변경 요소",
            "| arm | 그룹 | 성격 | 비교 대상 | 바뀌는 것 | 결합(분리 불가) |",
            "|---|---|---|---|---|---|",
        ]
        for n, a in s.arms.items():
            L.append(
                f"| {n} | {a.group} | {a.fidelity} | {a.vs or '-'} | {'; '.join(a.changes) or '-'} | {'; '.join(a.couples) or '-'} |"
            )
    if budget is not None:
        L += [
            "",
            "## 사용량(로컬 가드 기준, 공급자 한도 아님)",
            "```json",
            json.dumps(budget, ensure_ascii=False, indent=1),
            "```",
        ]
    p = out / "experiment_report.md"
    p.write_text("\n".join(L) + "\n", encoding="utf-8")
    return p
