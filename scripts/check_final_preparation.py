"""Offline final-preparation gate. Does not instantiate pipelines or call APIs."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
from copy import deepcopy
from pathlib import Path

from check_reranker_profiles import changes, compare_profiles

from brag.config import load_config

REQUIRED = {
    "main_with_PR136": "0994ba7",
    "PR133": "d3d977c",
    "PR135": "043d766",
    "PR139": "cb1257f",
    "PR140": "6f41d66",
    "PR141": "d660859",
}


def check(root: Path) -> dict:
    ancestry = {
        name: subprocess.run(
            ["git", "merge-base", "--is-ancestor", sha, "HEAD"], cwd=root, capture_output=True
        ).returncode
        == 0
        for name, sha in REQUIRED.items()
    }
    a = load_config(root / "configs/final_preparation/bge_v16.yaml")
    b = load_config(root / "configs/final_preparation/bge_v17.yaml")
    x, y = deepcopy(a), deepcopy(b)
    x.pop("name", None)
    y.pop("name", None)
    prompt_diff = changes(x, y)
    q = load_config(root / "configs/experiments/DAY5_reranker_qwen_candidate.yaml")
    g = load_config(root / "configs/experiments/DAY5_reranker_bge_candidate.yaml")
    pair = compare_profiles(g, q, source=root / "src/brag/retrieve/cross_rerank.py")
    tree = ast.parse((root / "src/brag/pipeline.py").read_text(encoding="utf-8-sig"))
    quantize = any(
        isinstance(n, ast.Call)
        and any(k.arg == "quantize" for k in n.keywords)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "CrossEncoderReranker"
        for n in ast.walk(tree)
    )
    review = a.get("integration_review", {})
    approved = bool(
        review.get("approved") and re.fullmatch(r"[0-9a-f]{40}", str(review.get("pr138_sha", "")))
    )
    if approved:
        approved = (
            subprocess.run(
                ["git", "merge-base", "--is-ancestor", review["pr138_sha"], "HEAD"],
                cwd=root,
                capture_output=True,
            ).returncode
            == 0
        )
    semantic_bound = bool(review.get("semantic_contract_bound"))
    candidate_bound = bool(re.fullmatch(r"[0-9a-f]{40}", str(review.get("candidate_sha", ""))))
    if candidate_bound:
        candidate_bound = (
            subprocess.run(
                ["git", "merge-base", "--is-ancestor", review["candidate_sha"], "HEAD"],
                cwd=root,
                capture_output=True,
            ).returncode
            == 0
        )
    data = {
        k: {"path": str(v), "exists": (root / v).exists()}
        for k, v in a.get("data", {}).items()
        if isinstance(v, str)
    }
    manifest = root / "data/manifest.json"
    return {
        "ancestry": ancestry,
        "quantize_forwarding": quantize,
        "prompt_only_differences": prompt_diff,
        "prompt_pair_valid": prompt_diff == ["generation.prompt_version"],
        "reranker_pair": pair,
        "data_paths": data,
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
        "pr138_final_approved": approved,
        "semantic_contract_bound": semantic_bound,
        "candidate_sha_bound": candidate_bound,
        "evaluation_ready": all(ancestry.values())
        and quantize
        and approved
        and semantic_bound
        and candidate_bound
        and prompt_diff == ["generation.prompt_version"]
        and all(v["exists"] for v in data.values()),
        "semantic_binding": "PENDING_FINAL_PR138_CONTRACT",
        "api_calls": 0,
        "model_loads": 0,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path.cwd())
    p.add_argument("--require-ready", action="store_true")
    a = p.parse_args()
    report = check(a.root.resolve())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if a.require_ready and not report["evaluation_ready"]:
        raise SystemExit(2)
