"""Check resolved reranker-only differences; never imports or loads a model."""

from __future__ import annotations

import argparse
import ast
import json
import re
from copy import deepcopy
from pathlib import Path

from brag.config import load_config

MODEL_KEYS = {"model", "device", "quantize", "batch_size"}


def changes(a, b, prefix=""):
    out = []
    for key in sorted(set(a) | set(b)):
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(a.get(key), dict) and isinstance(b.get(key), dict):
            out.extend(changes(a[key], b[key], path))
        elif key not in a or key not in b or a[key] != b[key]:
            out.append(path)
    return out


def compare_profiles(bge: dict, qwen: dict, *, source: Path) -> dict:
    left, right = deepcopy(bge), deepcopy(qwen)
    left.pop("name", None)
    right.pop("name", None)
    diff = changes(left, right)
    unexpected = [
        p for p in diff if p not in {f"optimization.local_rerank.{k}" for k in MODEL_KEYS}
    ]
    if unexpected:
        raise ValueError(f"non-reranker differences: {unexpected}")
    review = left.get("integration_review", {})
    pending = []
    for name in ("candidate_sha", "bge_revision", "qwen_revision"):
        if not re.fullmatch(r"[0-9a-f]{40}", str(review.get(name, ""))):
            pending.append(f"unbound_{name}")
    tree = ast.parse(source.read_text(encoding="utf-8-sig"))
    args = [
        arg.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef) and node.name == "CrossEncoderReranker"
        for method in node.body
        if isinstance(method, ast.FunctionDef) and method.name == "__init__"
        for arg in [*method.args.args, *method.args.kwonlyargs]
    ]
    if "quantize" not in args:
        pending.append("PR136_quantize_not_in_current_code")
    # PR136 exposes no revision pinning argument: metadata is not runtime enforcement.
    if "revision" not in args:
        pending.append("runtime_revision_pinning_unavailable")
    return {
        "differences": diff,
        "unexpected": unexpected,
        "ready": not pending,
        "pending": pending,
        "models_loaded": 0,
        "api_calls": 0,
        "fair_comparison_requires": "identical actual candidate order/context hashes and no fallback",
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("bge", type=Path)
    p.add_argument("qwen", type=Path)
    p.add_argument("--source", type=Path, default=Path("src/brag/retrieve/cross_rerank.py"))
    a = p.parse_args()
    print(json.dumps(compare_profiles(load_config(a.bge), load_config(a.qwen), source=a.source)))
