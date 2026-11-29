"""FINAL 설정 프로파일(FINAL_BASE·FINAL_RETRIEVAL)이 실험 arm 과 같고, 검색 개선 플래그가 꺼져 있으면 gc_f1 과 완전히 같음을 고정한다. API 호출 0."""

from __future__ import annotations

import copy

from brag.completeness import CompletenessConfig
from brag.config import load_config
from exp_day5 import experiment_plan as ep


def _norm(cfg):
    """설정 이름·명시적 false 플래그 표기만 다르고 동작이 같은지 비교하려고 이 둘을 뺀다(플래그 동작은 CompletenessConfig 로 따로 비교)."""
    c = copy.deepcopy(cfg)
    c.pop("name", None)
    c["optimization"].pop("generation_completeness", None)
    return c


def _flags(cfg):
    return CompletenessConfig.from_opt(cfg["optimization"])


def _resolved(name):
    return ep.resolve_arm_config(ep.load_arm_library(load_config)[name], load_config)


def test_final_base_equals_the_gc_f1_arm_and_enables_only_f1():
    base = load_config("configs/final/final_base.yaml")
    assert _norm(base) == _norm(_resolved("gc_f1")) and _flags(base) == _flags(_resolved("gc_f1"))
    cc = CompletenessConfig.from_opt(base["optimization"])
    assert (cc.requirement_aware, cc.relation_check, cc.selective_verify) == (True, False, False)
    assert base["optimization"]["selector"]["term_coverage"] is False  # 검색 개선은 기본 꺼짐


def test_final_retrieval_differs_from_final_base_only_in_term_coverage():
    base = load_config("configs/final/final_base.yaml")
    retr = load_config("configs/final/final_retrieval.yaml")
    assert retr["optimization"]["selector"]["term_coverage"] is True
    off = copy.deepcopy(retr)
    off["optimization"]["selector"]["term_coverage"] = False
    assert _norm(off) == _norm(base) and _flags(off) == _flags(
        base
    )  # 플래그 OFF 면 FINAL_BASE(=gc_f1) 동작 그대로
    assert _norm(retr) == _norm(_resolved("final_retrieval")) and _flags(retr) == _flags(base)
    assert ep.load_arm_library(load_config)["final_retrieval"].vs == "gc_f1"


def test_final_profiles_leave_the_144_and_operation_configs_untouched():
    for name in ("configs/base.yaml", "configs/final_preparation/bge_v16.yaml"):
        cfg = load_config(name)
        assert not CompletenessConfig.from_opt(cfg["optimization"]).any
    assert (
        load_config("configs/final_preparation/bge_v16.yaml")["optimization"]["selector"][
            "term_coverage"
        ]
        is False
    )
