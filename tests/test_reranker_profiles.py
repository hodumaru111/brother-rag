import importlib.util
from copy import deepcopy
from pathlib import Path

import pytest

from brag.config import load_config

spec = importlib.util.spec_from_file_location("profiles", "scripts/check_reranker_profiles.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


def pair():
    return (
        load_config("configs/experiments/DAY5_reranker_bge_candidate.yaml"),
        load_config("configs/experiments/DAY5_reranker_qwen_candidate.yaml"),
    )


def test_only_reranker_identity_deployment_differ():
    a, b = pair()
    report = mod.compare_profiles(a, b, source=Path("src/brag/retrieve/cross_rerank.py"))
    assert report["unexpected"] == [] and not report["ready"]
    assert report["models_loaded"] == 0
    assert "PR136_quantize_not_in_current_code" not in report["pending"]


@pytest.mark.parametrize(
    "path",
    [
        ("generation", "prompt_version"),
        ("top_k_final",),
        ("optimization", "local_rerank", "candidates"),
        ("optimization", "relation", "place"),
        ("data", "chunks"),
    ],
)
def test_non_reranker_difference_rejected(path):
    a, b = pair()
    b = deepcopy(b)
    node = b
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = "changed"
    with pytest.raises(ValueError, match="non-reranker"):
        mod.compare_profiles(a, b, source=Path("src/brag/retrieve/cross_rerank.py"))
