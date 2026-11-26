"""Discovery helpers for the beginner-friendly UI: PR relevance, PR<->config relationship, environment auto-detection.

Principles: nothing hard-coded to a PR number/SHA; relationships are derived from PR files/title/body and are only
recommended when there is evidence; unknown stays unknown (the developer picks manually).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import lab_ui as L

# Observed review roles on this repo (editable in "환경 및 고급 설정"). Used only for the A/B/C filter.
DEFAULT_ROLES = {"wjs0951467-wq": "A", "lsh0555": "B", "hodumaru111": "C"}
EVAL_LAB_PREFIXES = (
    "src/brag/evaluate/",
    "scripts/competition_mvp/",
    "docs/EVALUATION_LAB",
    "docs/COMPETITION_MVP",
)
SPECIAL = {"af_ultimate/": "AF Ultimate 실험 harness(자체 monkeypatch 방식)"}


def paths_of(pr):
    return [f["path"] for f in pr.get("files", [])]


def pr_kind(pr):
    """RAG_CANDIDATE | EVAL_LAB | DOCS_OR_TESTS_ONLY | UNKNOWN. Evaluation Lab / docs / tests PRs are hidden by default."""
    paths = paths_of(pr)
    if not paths:
        return "UNKNOWN"
    rag = [p for p in paths if p.startswith(L.RAG_PREFIXES) and not p.startswith(EVAL_LAB_PREFIXES)]
    if rag:
        return "RAG_CANDIDATE"
    if any(p.startswith(EVAL_LAB_PREFIXES) for p in paths):
        return "EVAL_LAB"
    if all(p.startswith(L.NON_RAG_ROOTS) or p.endswith(".md") for p in paths):
        return "DOCS_OR_TESTS_ONLY"
    return "UNKNOWN"


def special_flags(pr):
    return [why for pre, why in SPECIAL.items() if any(p.startswith(pre) for p in paths_of(pr))]


def role_of(pr, roles):
    return roles.get((pr.get("author") or {}).get("login", ""), "?")


def submission_hint(gh):
    """The 'submitted baseline' cannot be known from Git alone. Suggest PRs that other PR bodies/titles call the submitted configuration."""
    hits = {}
    for p in gh["prs"]:
        text = (p.get("title") or "") + "\n" + (p.get("body") or "")
        for m in re.finditer(r"제출\s*(?:구성|기준)[^#\n]{0,25}#(\d+)", text):
            hits.setdefault(int(m.group(1)), []).append(
                f"PR #{p['number']} 본문: ...{m.group(0)[:60]}"
            )
    return hits


def _text(pr):
    return ((pr.get("title") or "") + "\n" + (pr.get("body") or "")).lower()


def _mention_len(stem, text):
    """Longest underscore-token suffix of the config stem (>=2 tokens) that appears as a whole token run in text; 0 if none."""
    toks = stem.lower().split("_")
    for k in range(len(toks), 1, -1):
        suffix = "_".join(toks[-k:])
        if re.search(r"(?<![a-z0-9_])" + re.escape(suffix) + r"(?![a-z0-9_])", text):
            return k
    return 0


def candidate_configs(pr, wt_configs):
    """Configs this PR touched (certain) plus configs whose distinguishing name is mentioned in PR title/body (mentioned)."""
    touched = [
        p for p in paths_of(pr) if p.startswith("configs/") and p.endswith((".yaml", ".yml"))
    ]
    text = _text(pr)
    mentioned = [
        c for c in wt_configs if c not in touched and _mention_len(Path(c).stem, text) >= 3
    ]
    return touched, mentioned


def recommend_config(pr, touched, mentioned, hint_token=None):
    """Recommend only with unambiguous evidence; otherwise None (the developer chooses).

    1) another PR names the submitted config next to this PR number (hint_token) and exactly one candidate matches it;
    2) exactly one candidate is named in this PR's title/body; 3) the PR touched/mentioned only one config.
    """
    allc = touched + mentioned
    if hint_token:
        hit = [c for c in allc if Path(c).stem.lower().endswith(hint_token.lower())]
        if len(hit) == 1:
            return hit[0], f"다른 PR 이 이 PR 의 '{hint_token}' 를 제출 구성으로 지칭"
    text = _text(pr)
    named = [c for c in allc if _mention_len(Path(c).stem, text) >= 3]
    if len(named) == 1:
        return named[0], "PR 제목/본문에서 이 구성만 이름이 언급됨"
    if len(allc) == 1:
        return allc[0], "이 PR 이 다룬 유일한 구성"
    return None, ""


def submission_config_token(gh, pr_number):
    """Config name that another PR wrote right after '제출 구성(#<pr_number> ...)', if any."""
    for p in gh["prs"]:
        text = (p.get("title") or "") + chr(10) + (p.get("body") or "")
        m = re.search(
            r"제출\s*(?:구성|기준)[^#\n]{0,25}#" + str(pr_number) + r"[\s`]*([A-Za-z0-9_]{4,})",
            text,
        )
        if m:
            return m.group(1)
    return None


def friendly_name(stem):
    """Readable Korean-friendly label from observable tokens only (no invented marketing names)."""
    toks = stem.split("_")
    out = []
    for t in toks:
        out.append(
            {
                "B": "",
                "hybrid": "하이브리드검색",
                "minmax": "점수정규화",
                "rerank": "LLM리랭크",
                "xrr20": "로컬리랭커(후보20)",
                "mx": "모델슬롯",
            }.get(t, t)
        )
    return " ".join(x for x in out if x) or stem


def traits(summary):
    """Traits derived only from resolved flags (stated as config facts, not performance claims)."""
    t = []
    lr, ll = (summary.get("local_rerank") or {}), (summary.get("llm_rerank") or {})
    t.append("로컬 리랭커 사용" if lr.get("enabled") else "로컬 리랭커 없음")
    t.append("LLM 리랭크 사용(호출·토큰 증가)" if ll.get("enabled") else "LLM 리랭크 없음")
    if summary.get("top_k_final"):
        t.append(f"최종 근거 {summary['top_k_final']}개")
    return t


def eval_history(code_sha, config_fp):
    """Results that belong to THIS exact configuration: same Git SHA AND same config fingerprint, finished runs only.

    Never matched by SHA alone (one PR can hold several configs). Returns [] when the fingerprint is unknown.
    """
    out = []
    if not config_fp:
        return out
    for p in sorted((L.WORK / "exports").glob("*.eval-lab-result.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            c = d["conditions"]
            if (
                c["code_sha"] == code_sha
                and c["config_fingerprint"] == config_fp
                and d.get("complete")
            ):
                q = d["questions"]
                out.append(
                    {
                        "label": d["label"],
                        "n": len(q),
                        "evidence_ok": sum(bool(x["strict_gold_evidence"]) for x in q),
                        "exam": str(c.get("exam_sha256", ""))[:8],
                        "corpus": str(c.get("chunks_sha256", ""))[:8],
                    }
                )
        except Exception:  # noqa: BLE001
            continue
    return out


KEY_KO = {
    "top_k_final": "최종 근거 수",
    "optimization.local_rerank.per_model": "모델별 최소 근거 수",
    "optimization.local_rerank.search_weight": "검색 순위 반영 비율",
    "optimization.local_rerank.candidates": "리랭크 후보 수",
    "optimization.local_rerank.max_chars": "리랭크 입력 글자 수",
    "optimization.local_rerank.neighbors": "이웃 청크 추가 수",
    "optimization.local_rerank.enabled": "로컬 리랭커",
    "optimization.llm_rerank.enabled": "LLM 리랭크",
}


def diff_against(flat, base_flat, limit=6):
    """Human-readable differences (real config values) of a config versus a reference config."""
    keys = sorted(set(flat) | set(base_flat))
    rows = []
    for k in keys:
        a, b = flat.get(k), base_flat.get(k)
        if a != b and k != "name":
            rows.append(
                (KEY_KO.get(k, k), "(없음)" if a is None else a, "(없음)" if b is None else b)
            )
    return rows[:limit], len(rows)


def describe_config(stem, summary, siblings, ref_flat=None):
    """Name + explanation from resolved settings only (no guessing from file names)."""
    parts = []
    if summary.get("top_k_final"):
        parts.append(f"최종 근거 {summary['top_k_final']}개")
    lr = summary.get("local_rerank") or {}
    if lr.get("enabled"):
        parts.append(f"로컬 리랭커(후보 {lr.get('candidates')}개)")
        if lr.get("per_model"):
            parts.append(f"모델별 최소 {lr['per_model']}개 확보")
        if lr.get("neighbors"):
            parts.append(f"이웃 청크 {lr['neighbors']}개 추가")
    elif (summary.get("llm_rerank") or {}).get("enabled"):
        parts.append("LLM 리랭크")
    name = " · ".join(parts) if parts else stem
    diffs = []
    if ref_flat is not None:
        rows, n = diff_against(summary["flat"], ref_flat)
        diffs = [f"{k}: {b} → {a}" for k, a, b in rows]
    return name, diffs


# ---------- environment auto-detection (bounded, no disk-wide scan) ----------
def _importable(py, mods):
    r = subprocess.run(
        [
            py,
            "-E",
            "-c",
            "import importlib.util as u,sys;print(','.join(m for m in sys.argv[1:] if u.find_spec(m)))",
            *mods,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    return set(r.stdout.strip().split(",")) if r.returncode == 0 else set()


def discover_env(settings):
    """Look only at: saved settings, env vars, this repo's git worktrees/siblings (depth 1). Returns what was found; failures stay failures."""
    found = {
        "rag_python": [],
        "hf_cache": [],
        "site_packages": [],
        "env_file": [],
        "asset_sources": [],
        "api_key": False,
        "notes": [],
    }
    roots = []
    code, out, _ = L.sh(["git", "-C", str(L.ROOT), "worktree", "list", "--porcelain"])
    for line in out.splitlines():
        if line.startswith("worktree "):
            roots.append(Path(line[9:].strip()))
    if L.ROOT.parent.exists():
        roots += [p for p in sorted(L.ROOT.parent.iterdir())[:80] if p.is_dir() and p not in roots]
    roots = [r for r in roots if "ui\\worktrees" not in str(r) and "ui/worktrees" not in str(r)][
        :90
    ]
    if settings.get("rag_python") and Path(settings["rag_python"]).exists():
        found["rag_python"].append(settings["rag_python"])
    for r in roots:
        for rel in (".venv/Scripts/python.exe", ".venv/bin/python"):
            py = r / rel
            if (
                py.exists()
                and str(py) not in found["rag_python"]
                and (r / "src" / "brag" / "pipeline.py").exists()
            ):
                found["rag_python"].append(str(py))
        for rel in ("hf", ".cache/huggingface/hub"):
            if (r / rel / "models--BAAI--bge-reranker-v2-m3").exists():
                found["hf_cache"].append(str(r / rel))
        if (r / "site" / "torch").exists():
            found["site_packages"].append(str(r / "site"))
        if (r / ".env").exists() and any(
            ln.strip().startswith("OPENAI_API_KEY=")
            for ln in (r / ".env").read_text(encoding="utf-8", errors="ignore").splitlines()
        ):
            found["env_file"].append(str(r / ".env"))
        if (r / "data" / "processed").exists() and any(
            (r / "data" / "processed").glob("chunks_*.jsonl")
        ):
            found["asset_sources"].append(str(r))
    for var in ("HF_HUB_CACHE", "HF_HOME"):
        v = os.environ.get(var)
        if v:
            for cand in (Path(v), Path(v) / "hub"):
                if (cand / "models--BAAI--bge-reranker-v2-m3").exists():
                    found["hf_cache"].append(str(cand))
    home_hf = Path.home() / ".cache" / "huggingface" / "hub"
    if (home_hf / "models--BAAI--bge-reranker-v2-m3").exists():
        found["hf_cache"].append(str(home_hf))
    found["api_key"] = bool(os.environ.get("OPENAI_API_KEY")) or bool(found["env_file"])
    for k in ("rag_python", "hf_cache", "site_packages", "env_file", "asset_sources"):
        found[k] = list(dict.fromkeys(found[k]))
    found["python_ok"] = {}
    for py in found["rag_python"][:6]:
        mods = _importable(py, ["openai", "yaml", "torch", "sentence_transformers"])
        found["python_ok"][py] = {
            "RAG 기본 패키지": {"openai", "yaml"} <= mods,
            "torch/리랭커": {"torch", "sentence_transformers"} <= mods,
        }
    return found


def exec_status(pr):
    """Can the current Lab Adapter run this PR's code? -> (state, reason, how). state: BLOCKED | NEEDS_DATA | NEEDS_CONFIG | CHECK_ON_FETCH."""
    paths = paths_of(pr)
    if special_flags(pr):
        return (
            "BLOCKED",
            "AF Ultimate 계열: 자체 harness(af_ultimate.live)가 RagPipeline 을 monkeypatch 해서 실행합니다. 일반 YAML 로는 이 PR 의 변경이 적용되지 않습니다.",
            "연결 방법: Lab worker 에 AF harness 훅(LIVE.load_config 오버라이드, RagPipeline.answer/_search_queries 패치)을 재현하는 전용 Adapter(target 종류)를 추가해야 합니다. 별도 후속 작업입니다.",
        )
    touched = [p for p in paths if p.startswith("configs/") and p.endswith((".yaml", ".yml"))]
    if not touched and any(p.startswith("src/brag/ingest/") for p in paths):
        return (
            "NEEDS_DATA",
            "수집·청킹 코드 PR 입니다. 실행 구성(config)이 없고, 평가하려면 이 코드로 새로 만든 청크·색인이 필요합니다(평가 프로그램은 재청킹·재임베딩을 하지 않습니다).",
            "연결 방법: 이 PR 코드로 만든 청크·색인을 확보한 뒤 '고급 → 로컬 구성 직접 등록'으로 구성 파일과 함께 등록하세요.",
        )
    if not touched:
        return (
            "NEEDS_CONFIG",
            "이 PR 이 추가·수정한 실행 구성(config)을 찾지 못했습니다. 임의의 기본 구성을 연결하지 않습니다.",
            "연결 방법: 코드를 가져온 뒤 고급 설정에서 실행할 config 를 직접 지정하세요.",
        )
    return (
        "CHECK_ON_FETCH",
        "실행 구성 후보가 있습니다. 코드를 가져온 뒤 환경·자산을 점검합니다.",
        "",
    )


def filter_prs(prs, roles, role="전체", query="", state="전체"):
    """RAG-candidate PRs filtered by owner/state/search. A query that is a PR number also matches non-candidates (explicit intent); exact number first."""
    q = (query or "").strip().lstrip("#").lower()
    out = []
    for p in prs:
        exact = bool(q) and q.isdigit() and str(p["number"]) == q
        if not exact and pr_kind(p) != "RAG_CANDIDATE":
            continue
        if role != "전체" and role_of(p, roles) != role:
            continue
        if state == "병합 완료" and p["state"] != "MERGED":
            continue
        if state == "개발 중" and p["state"] != "OPEN":
            continue
        if (
            q
            and not exact
            and q not in p["title"].lower()
            and not (q.isdigit() and q in str(p["number"]))
        ):
            continue
        out.append(p)
    out.sort(key=lambda p: (not (q.isdigit() and str(p["number"]) == q), -p["number"]))
    return out
