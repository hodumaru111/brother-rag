"""Logic for the Evaluation Lab web UI (no Streamlit import here, so it is unit-testable).

Reuses the existing Competition MVP CLI (competition_cli.py) for prepare / plan / preflight / run / report.
Nothing here stores or prints API keys; keys are passed to the child process environment only.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
MVP = ROOT / "scripts" / "competition_mvp"
WORK = ROOT / ".cache" / "evaluation-lab" / "ui"
CLI = MVP / "competition_cli.py"
REPO = "hodumaru111/brother-rag"
RAG_PREFIXES = ("src/brag/", "configs/", "af_ultimate/")
NON_RAG_ROOTS = ("docs/", "tests/", "eval/", ".github/")
EXPORT_SCHEMA = "eval-lab-result-1"
PROFILES_YAML = MVP / "configs" / "exam-profiles.yaml"
CATEGORY_ORDER = [
    "single_spec",
    "model_compare",
    "usage_setup",
    "table_footnote_exception",
    "troubleshooting",
    "multi_evidence",
    "qsg",
    "no_evidence",
]
DIFF_LABEL = {"하": "low", "중": "mid", "상": "high", "혼합": "mixed"}


def sh(cmd, cwd=None, env=None, timeout=180):
    r = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return r.returncode, r.stdout, r.stderr


def cli(*args, timeout=600):
    """Run a competition_cli.py subcommand with the Lab python (this interpreter)."""
    code, out, err = sh(
        [sys.executable, "-E", "-B", "-X", "utf8", str(CLI), *map(str, args)],
        cwd=str(ROOT),
        timeout=timeout,
    )
    return code, out.strip(), err.strip()


# ---------- GitHub sync (gh CLI; read-only; cached) ----------
def _cache_path():
    WORK.mkdir(parents=True, exist_ok=True)
    return WORK / "github_cache.json"


def load_cache():
    p = _cache_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def sync_github(force=False, max_age_s=600, repo=REPO):
    cache = load_cache()
    if (
        cache
        and cache.get("v") == 2
        and not force
        and time.time() - cache["fetched_at"] < max_age_s
    ):
        return cache
    code, out, err = sh(["gh", "api", f"repos/{repo}/commits/main"])
    if code:
        raise RuntimeError("gh api failed (gh auth login 필요?): " + err[:200])
    m = json.loads(out)
    main = {
        "sha": m["sha"],
        "date": m["commit"]["committer"]["date"],
        "message": m["commit"]["message"].splitlines()[0],
    }
    code, out, err = sh(
        [
            "gh",
            "pr",
            "list",
            "--repo",
            repo,
            "--state",
            "all",
            "--limit",
            "120",
            "--json",
            "number,title,body,files,state,mergedAt,author,headRefName,headRefOid,isDraft,updatedAt,mergeCommit",
        ]
    )
    if code:
        raise RuntimeError("gh pr list failed: " + err[:200])
    prs = json.loads(out)
    code, out, err = sh(
        [
            "gh",
            "api",
            f"repos/{repo}/branches?per_page=100",
            "--paginate",
            "--jq",
            ".[]|{name:.name,sha:.commit.sha}",
        ]
    )
    branches = [json.loads(line) for line in out.splitlines() if line.strip()] if not code else []
    cache = {
        "v": 2,
        "fetched_at": time.time(),
        "repo": repo,
        "main": main,
        "prs": prs,
        "branches": branches,
    }
    _cache_path().write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return cache


def pr_files(number, repo=REPO):
    code, out, err = sh(["gh", "pr", "view", str(number), "--repo", repo, "--json", "files"])
    if code:
        raise RuntimeError(err[:200])
    return [f["path"] for f in json.loads(out)["files"]]


def classify_files(paths):
    """RAG candidate only if it touches RAG code/config; docs/tests-only PRs are not auto-registered."""
    rag = [
        p for p in paths if p.startswith(RAG_PREFIXES) and not p.startswith("src/brag/evaluate/")
    ]
    if rag:
        return "RAG_CANDIDATE", rag
    if paths and all(p.startswith(NON_RAG_ROOTS) or p.endswith(".md") for p in paths):
        return "DOCS_OR_TESTS_ONLY", []
    return "UNKNOWN_REVIEW_MANUALLY", []


# ---------- isolated worktree at a pinned SHA ----------
def fetch_ref(kind, value):
    """kind: pr|branch|main. Only fetches objects into this clone (no branch changes)."""
    if (
        kind == "merged"
    ):  # merged PR: pin the merge commit on main (squash merges differ from the PR head)
        code, out, err = sh(["git", "-C", str(ROOT), "fetch", "origin", "main"])
        code, out, err = sh(["git", "-C", str(ROOT), "cat-file", "-e", value])
        if code:
            raise RuntimeError("merge commit not found after fetching main: " + value)
        return value
    ref = {"pr": f"pull/{value}/head", "branch": value, "main": "main"}[kind]
    code, out, err = sh(["git", "-C", str(ROOT), "fetch", "origin", ref])
    if code:
        raise RuntimeError("git fetch failed: " + err[:200])
    code, out, err = sh(["git", "-C", str(ROOT), "rev-parse", "FETCH_HEAD"])
    return out.strip()


def ensure_worktree(sha):
    wt = WORK / "worktrees" / sha[:12]
    if wt.exists():
        code, head, _ = sh(["git", "-C", str(wt), "rev-parse", "HEAD"])
        if head.strip() != sha:
            raise RuntimeError("existing worktree is at a different SHA: " + str(wt))
        return wt
    wt.parent.mkdir(parents=True, exist_ok=True)
    code, out, err = sh(["git", "-C", str(ROOT), "worktree", "add", "--detach", str(wt), sha])
    if code:
        raise RuntimeError("git worktree add failed: " + err[:300])
    return wt


def diff_summary(wt, base="origin/main"):
    code, out, _ = sh(["git", "-C", str(wt), "diff", "--stat", f"{base}...HEAD"])
    return out.strip()[-1500:]


def list_configs(wt):
    cfgs = (
        sorted(p for p in (Path(wt) / "configs").rglob("*.yaml"))
        if (Path(wt) / "configs").exists()
        else []
    )
    return [str(p.relative_to(wt)).replace("\\", "/") for p in cfgs]


_SUMMARY_SCRIPT = r"""
import hashlib, json, os, sys
os.environ["PYTHON_DOTENV_DISABLED"] = "1"
sys.path.insert(0, sys.argv[1] + "/src")
from brag.config import load_config
c = load_config(sys.argv[2])
o = c.get("optimization", {}) or {}
def flat(d, pre=""):
    out = {}
    for k, v in d.items():
        key = pre + k
        if isinstance(v, dict):
            out.update(flat(v, key + "."))
        else:
            out[key] = json.dumps(v, ensure_ascii=False, default=str)
    return out
fp = hashlib.sha256(json.dumps(c, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
print(json.dumps({"chunks": (c.get("data") or {}).get("chunks"), "index_dir": (c.get("data") or {}).get("index_dir"),
  "local_rerank": o.get("local_rerank"), "llm_rerank": o.get("llm_rerank"), "top_k_final": c.get("top_k_final"),
  "generate_model": (c.get("generate") or {}).get("model"), "embedding": (c.get("embedding") or {}).get("model"),
  "fingerprint": fp, "flat": flat(c)}, ensure_ascii=False, default=str))
"""


def resolve_config(rag_python, wt, config_rel):
    """Resolve `extends` using the RAG checkout's own loader (needs the RAG python env)."""
    code, out, err = sh(
        [
            rag_python,
            "-E",
            "-B",
            "-X",
            "utf8",
            "-c",
            _SUMMARY_SCRIPT,
            str(wt),
            str(Path(wt) / config_rel),
        ]
    )
    if code:
        raise RuntimeError("config load failed in RAG env: " + err[-300:])
    return json.loads(out.strip().splitlines()[-1])


def asset_report(wt, summary):
    """Missing assets are reported, never faked. Returns list of (label, path, exists)."""
    wt = Path(wt)
    rows = []
    for label, rel in (("chunks", summary.get("chunks")), ("index_dir", summary.get("index_dir"))):
        p = wt / rel if rel else None
        rows.append((label, str(p) if p else "(config 에 없음)", bool(p and p.exists())))
    rows.append(
        ("manifest", str(wt / "data" / "manifest.json"), (wt / "data" / "manifest.json").exists())
    )
    lr = summary.get("local_rerank") or {}
    if lr.get("enabled"):
        rows.append(
            (
                "local rerank model",
                f"{lr.get('model')} (HF 오프라인 캐시 + torch/sentence-transformers 필요)",
                None,
            )
        )
    return rows


def copy_assets_from(src_repo, wt, summary):
    """Reuse already-downloaded assets from another local checkout (copy only, hash printed). No downloads."""
    import shutil

    done = []
    for rel in (summary.get("chunks"), summary.get("index_dir")):
        if not rel:
            continue
        s, d = Path(src_repo) / rel, Path(wt) / rel
        if not s.exists() or d.exists():
            continue
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(s, d) if s.is_dir() else shutil.copy2(s, d)
        done.append(rel)
    return done


# ---------- banks / Gold state ----------
BANKS_DIR = MVP / "banks"
BLIND_DIR = ROOT / ".cache" / "evaluation-lab" / "blind-banks"
SMOKE4_LABEL = "Smoke4 · 연결 점검 4문항"


def load_catalog():
    p = BANKS_DIR / "BANK_CATALOG.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"banks": []}


def bank_entries():
    """Ordered name -> entry. Dev banks first, blind banks last. Blind banks exist only if imported locally (never in Git)."""
    out = {
        SMOKE4_LABEL: {
            "id": "SMOKE4",
            "blind": False,
            "bank": str(BANKS_DIR / "SMOKE4_APPROVED_BANK.json"),
            "review": str(BANKS_DIR / "SMOKE4_GOLD_REVIEW.json"),
            "authority": str(BANKS_DIR / "GOLD_AUTHORITY.json"),
            "registry": None,
            "available": True,
            "registered": 4,
            "group": "개발용",
        }
    }
    order = [
        "DAY4_REASONING30",
        "MIX100_V2",
        "V6_DEV112",
        "V6_REASON30",
        "ALL_APPROVED_NONBLIND",
        "V6_REASON30B",
        "V6_MAX15",
        "V6_MAX15B",
    ]
    cat = {b["id"]: b for b in load_catalog()["banks"]}
    for bid in order:
        b = cat.get(bid)
        if not b:
            continue
        base = BLIND_DIR if b["blind"] else BANKS_DIR
        ok = (base / b["bank"]).exists()
        name = ("🔒 블라인드 · " if b["blind"] else "") + b["label"]
        out[name] = {
            "id": bid,
            "blind": b["blind"],
            "bank": str(base / b["bank"]),
            "review": str(base / b["review"]),
            "authority": str(BANKS_DIR / b["authority"]),
            "registry": str(base / b["registry"]),
            "available": ok,
            "registered": b["registered"],
            "in_engine": b["in_engine_bank"],
            "excluded": b["excluded_reasons"],
            "independent_evidence": b.get("independent_evidence"),
            "group": "블라인드(로컬 전용)" if b["blind"] else "개발용",
        }
    return out


def bank_paths(name):
    e = bank_entries()[name]
    if not e["available"]:
        return None, None, None
    return e["bank"], e["review"], e["authority"]


def profile_capacity(bank, sizes=(30, 50, 100), difficulty="혼합"):
    """Which lesson profiles can really be frozen from this bank (uses the engine's own selection; nothing is faked)."""
    sys.path.insert(0, str(ROOT / "src"))
    from brag.evaluate.lab import competition_exam as CE

    b = CE.read_json(bank)
    profs, _ = load_profiles()
    out = {}
    for pid in profs:
        row = {}
        for n in sizes:
            try:
                CE.choose(b, n, profiles=PROFILES_YAML, profile=pid, difficulty=difficulty)
                row[n] = "가능"
            except Exception as exc:  # noqa: BLE001
                m = str(exc)
                row[n] = "문항 부족" if "shortfall" in m else ("출제 불가: " + m[:50])
        out[pid] = row
    return out


def registry_notes(bank_path):
    """qid -> (trap, solve memo) from the bank registry; used only for post-run wrong-answer analysis (never sent to the RAG)."""
    reg = Path(str(bank_path).replace(".bank.json", ".registry.json"))
    if not reg.exists():
        return {}
    d = json.loads(reg.read_text(encoding="utf-8"))
    return {
        i["qid"]: (i.get("trap"), i.get("solve_memo"))
        for i in d.get("items", [])
        if i.get("trap") or i.get("solve_memo")
    }


def gold_status(bank, review, authority):
    if not (review and authority):
        return {"approved": False, "approved_count": 0, "reason": "Gold 검수 기록 없음 (후보 상태)"}
    code, out, err = cli(
        "competition-candidates", "--bank", bank, "--gold-review", review, "--authority", authority
    )
    if code or not out.startswith("{"):
        return {"approved": False, "approved_count": 0, "reason": out or err}
    d = json.loads(out)
    return {
        "approved": d["approved"],
        "approved_count": d["approved_count"],
        "items": d["items"],
        "reason": "",
    }


def bank_summary(bank):
    code, out, err = cli("competition-candidates", "--bank", bank)
    if code or not out.startswith("{"):
        # candidate banks may not follow the frozen schema -> read raw
        d = json.loads(Path(bank).read_text(encoding="utf-8"))
        return d.get("items", [])
    return json.loads(out)["items"]


def exam_options(approved_count):
    """What the CLI can freeze (honest about limits): smoke 3-5, or 30/50/100."""
    opts = [n for n in (3, 4, 5) if n <= approved_count]
    opts += [("정규", n) for n in (30, 50, 100) if n <= approved_count]
    return opts


# ---------- run state / results ----------
def fingerprint_file(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run_progress(run_dir, planned):
    db = Path(run_dir) / "results.sqlite"
    done = 0
    if db.exists():
        c = sqlite3.connect(f"file:{str(db).replace(chr(92), '/')}?mode=ro", uri=True)
        done = c.execute("select count(*) from results").fetchone()[0]
        c.close()
    budget = None
    bdb = Path(run_dir) / "budget.sqlite"
    if bdb.exists():
        c = sqlite3.connect(f"file:{str(bdb).replace(chr(92), '/')}?mode=ro", uri=True)
        rows = c.execute("select status,llm,embedding,reserved,cost from requests").fetchall()
        halted = c.execute("select reason from budget_halt").fetchall()
        c.close()
        budget = {
            "requests": len(rows),
            "llm": sum(r[1] for r in rows),
            "embedding": sum(r[2] for r in rows),
            "confirmed_cost_usd": round(sum(float(r[4]) for r in rows if r[4]), 6),
            "uncertain": sum(r[0] != "SETTLED" for r in rows),
            "halt": [h[0] for h in halted],
        }
    return {"done": done, "planned": planned, "budget": budget}


def load_results(run_dir):
    db = Path(run_dir) / "results.sqlite"
    c = sqlite3.connect(f"file:{str(db).replace(chr(92), '/')}?mode=ro", uri=True)
    rows = []
    for _k, payload in c.execute("select key,payload from results order by key"):
        d = json.loads(payload)
        r, s = d["response"], d["score"]
        calls = r.get("llm_calls", [])
        rows.append(
            {
                "qid": d["qid"],
                "question": d["question"],
                "answer": r["answer"],
                "status": r["status"],
                "abstained": r["abstained"],
                "evidence": [(e["document_id"], e["page"]) for e in r.get("evidence", [])],
                "strict_gold_evidence": s.get("strict_gold_evidence"),
                "auto_grade": s["grade"]["outcome"],
                "answer_proxy": s.get("answer_proxy"),
                "diagnosis": s.get("diagnosis"),
                "gold_answer": d["item"].get("gold_answer"),
                "key_facts": d["item"].get("key_facts", []),
                "target_models": d["item"].get("target_models", []),
                "latency_s": round(d["latency_ms"] / 1000, 1),
                "llm_calls": len(calls),
                "llm_purposes": [x["purpose"] for x in calls],
                "input_tokens": sum(x.get("input_tokens", 0) for x in calls),
                "output_tokens": sum(x.get("output_tokens", 0) for x in calls),
                "local_rerank_ok": (r.get("trace") or {}).get("local_rerank_ok"),
            }
        )
    c.close()
    return rows


def numeric_rescore(rows):
    """Numeric-spec rescoring only (strict; uncertain stays REVIEW_REQUIRED). Do not use for reasoning questions."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("rescore_numeric", MVP / "rescore_numeric.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    out = {}
    for r in rows:
        if r["status"] == "answered" and not r["abstained"] and r["key_facts"]:
            out[r["qid"]] = m.rescore(r["answer"], r["key_facts"], r["target_models"])[0]
    return out


# ---------- export / import / comparability ----------
def export_result(plan_path, run_dir, out_path, label=""):
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    b, t = plan["binding"], plan["targets"][0]
    rows = load_results(run_dir)
    exam, qmeta = exam_info(plan_path)
    prog = run_progress(run_dir, plan["total_runs"])
    nr = numeric_rescore(rows)
    doc = {
        "schema": EXPORT_SCHEMA,
        "label": label or t["label"],
        "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "conditions": {
            "exam_sha256": b["exam_sha256"],
            "gold_sha256": b["gold_sha256"],
            "gold_version": b["gold_version"],
            "policy_id": b["policy_id"],
            "policy_version": b["policy_version"],
            "policy_fingerprint": b["policy_fingerprint"],
            "repeats": b["repeats"],
            "question_count": b["question_count"],
            "code_sha": t["code_sha"],
            "config_fingerprint": t["config_fingerprint"],
            "chunks_sha256": t["chunks_sha256"],
            "index_version": t["index_version"],
        },
        "exam_selection": exam.get("selection"),
        "complete": prog["done"] == plan["total_runs"]
        and not (prog["budget"] or {}).get("uncertain"),
        "usage": prog["budget"],
        "questions": [
            {
                "qid": r["qid"],
                "type": (qmeta.get(r["qid"]) or {}).get("type"),
                "difficulty": (qmeta.get(r["qid"]) or {}).get("difficulty"),
                "status": r["status"],
                "abstained": r["abstained"],
                "strict_gold_evidence": r["strict_gold_evidence"],
                "numeric_rescore": nr.get(r["qid"]),
                "auto_grade": r["auto_grade"],
                "llm_calls": r["llm_calls"],
                "input_tokens": r["input_tokens"],
                "output_tokens": r["output_tokens"],
                "latency_s": r["latency_s"],
                "local_rerank_ok": r["local_rerank_ok"],
            }
            for r in rows
        ],
    }
    Path(out_path).write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return doc


HARD = ("exam_sha256", "gold_sha256", "policy_fingerprint", "repeats")
CORPUS = ("chunks_sha256", "index_version")


def comparability(docs, allow_corpus_diff=False):
    """Returns (ok, reasons). Results with different exam/gold/policy/repeats or incomplete runs are never compared as the same exam."""
    reasons = []
    if len(docs) < 2:
        return False, ["비교하려면 결과가 2개 이상 필요"]
    for d in docs:
        if d.get("schema") != EXPORT_SCHEMA:
            reasons.append(f"{d.get('label')}: 지원하지 않는 형식")
        if not d.get("complete"):
            reasons.append(f"{d.get('label')}: 실행 미완료 또는 미확정 요청 있음")
    base = docs[0]["conditions"]
    for d in docs[1:]:
        for k in HARD:
            if d["conditions"].get(k) != base.get(k):
                reasons.append(f"{d['label']}: {k} 불일치")
        for k in CORPUS:
            if d["conditions"].get(k) != base.get(k) and not allow_corpus_diff:
                reasons.append(
                    f"{d['label']}: {k} 불일치(코퍼스/색인 다름, 참고용 비교만 허용 시 체크)"
                )
    return not reasons, reasons


def compare_table(docs):
    qids = sorted({q["qid"] for d in docs for q in d["questions"]})
    rows = []
    for qid in qids:
        row = {"qid": qid}
        for d in docs:
            q = next((x for x in d["questions"] if x["qid"] == qid), None)
            row[d["label"]] = (
                None
                if q is None
                else f"{q['numeric_rescore'] or q['auto_grade']} / ev={q['strict_gold_evidence']} / tok={q['input_tokens']}+{q['output_tokens']} / {q['latency_s']}s"
            )
        rows.append(row)
    return rows


def safe_name(s):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s)[:60]


# ---------- existing lesson profiles (Phase 2 engine reused; nothing re-implemented) ----------
def load_profiles(path=None):
    import yaml

    d = yaml.safe_load(Path(path or PROFILES_YAML).read_text(encoding="utf-8"))
    return {p["profile_id"]: p for p in d["profiles"]}, d


def profile_preview(
    profile, questions=30, difficulty="mixed", cat_w=None, diff_w=None, tags=None, path=None
):
    """Calls the existing `profile-preview` command (no evaluation, no API)."""
    args = [
        "profile-preview",
        "--profiles-config",
        str(path or PROFILES_YAML),
        "--profile",
        profile,
        "--questions",
        questions,
        "--difficulty",
        difficulty,
    ]
    if cat_w:
        args += ["--category-weights", cat_w]
    if diff_w:
        args += ["--difficulty-weights", diff_w]
    if tags:
        args += ["--focus-tags", tags]
    code, out, err = cli(*args)
    return (json.loads(out) if out.startswith("{") else None), (err or out if code else "")


def exam_info(plan_path):
    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    exam = json.loads(Path(plan["exam_path"]).read_text(encoding="utf-8"))
    return exam, {
        i["item"]["qid"]: {"type": i.get("lab_category"), "difficulty": i.get("difficulty")}
        for i in exam["items"]
    }


def breakdown(rows, qmeta, key, nr=None):
    """Per-type / per-difficulty results from stored data (strict evidence, numeric rescore, tokens)."""
    out = {}
    for r in rows:
        k = (qmeta.get(r["qid"]) or {}).get(key) or "(없음)"
        g = out.setdefault(
            k, {"n": 0, "answered": 0, "evidence_ok": 0, "numeric_match": 0, "input_tokens": 0}
        )
        g["n"] += 1
        g["answered"] += r["status"] == "answered" and not r["abstained"]
        g["evidence_ok"] += bool(r["strict_gold_evidence"])
        g["numeric_match"] += (nr or {}).get(r["qid"]) == "MATCH_NUMERIC_STRICT"
        g["input_tokens"] += r["input_tokens"]
    return out


def compare_breakdown(docs, key):
    """Per-type/difficulty comparison across exported results (same exam only; caller checks comparability)."""
    out = {}
    for d in docs:
        for q in d["questions"]:
            k = q.get(key) or "(없음)"
            g = out.setdefault(k, {}).setdefault(
                d["label"], {"n": 0, "evidence_ok": 0, "numeric_match": 0, "input_tokens": 0}
            )
            g["n"] += 1
            g["evidence_ok"] += bool(q["strict_gold_evidence"])
            g["numeric_match"] += q.get("numeric_rescore") == "MATCH_NUMERIC_STRICT"
            g["input_tokens"] += q["input_tokens"]
    return out


def subset_qids(items, cats=None, diffs=None, models=None, n=None, seed=0):
    """Pick an approved subset by filters; deterministic sampling by seed (selection happens here, the engine freezes the exact ids)."""
    import random

    rows = items
    if cats:
        rows = [r for r in rows if r["lab_category"] in cats]
    if diffs:
        rows = [r for r in rows if r["difficulty"] in diffs]
    if models:
        rows = [r for r in rows if set(models) & set(r["item"].get("target_models") or [])]
    ids = sorted(r["item"]["qid"] for r in rows)
    if n and n < len(ids):
        ids = sorted(random.Random(int(seed)).sample(ids, n))
    return ids
