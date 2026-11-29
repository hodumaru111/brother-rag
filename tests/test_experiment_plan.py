"""실험 구성 라이브러리·E-03 사다리·사전 점검·호출/비용 추정(exp_day5.experiment_plan). 실제 YAML 을 읽지만 API 호출 0."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brag.config import load_config
from brag.generate.llm import LLMError
from exp_day5 import experiment_plan as ep
from exp_day5.experiment_cli import build_entries, needs_brochure

LOAD = load_config


@pytest.fixture(scope="module")
def lib():
    return ep.load_arm_library(LOAD)


def flat_cfg(arm: ep.Arm):
    return ep.flatten(ep.apply_overrides(LOAD(arm.base_config), arm.overrides))


# ───────────── E-03 사다리 구조 ─────────────
def test_28_config_differences_split_into_26_grouped_keys_plus_2_data_keys():
    v7, lean = LOAD(ep.CFG_V7), LOAD(ep.CFG_LEAN_V16)
    fwd, rev, unassigned = ep.derive_groups(v7, lean)
    assert unassigned == []  # 어떤 차이도 그룹 밖에 남지 않는다
    a, b = ep.flatten(v7), ep.flatten(lean)
    diff = [k for k in set(a) | set(b) if a.get(k, "∅") != b.get(k, "∅") and k != "name"]
    assert len(diff) == 28  # ENV_SYNC 의 "28개 키" 와 일치
    assert sum(len(v) for v in rev.values()) == 26 and set(ep.DATA_KEYS) <= set(diff)
    assert {g for g, v in rev.items() if v} == {n for n, _ in ep.GROUPS}


def test_forward_ladder_changes_exactly_one_group_per_step_and_ends_at_lean(lib):
    forward = [a for a in lib.values() if a.group == "e03-forward"]
    chain = {a.name: a for a in forward}
    order = ["e03_v7_d1"] + [f"e03_f_{n}" for n, _ in ep.GROUPS]
    assert [a.name for a in forward if a.name in order] == sorted(order, key=order.index) or set(
        order
    ) == set(chain)
    fwd, _, _ = ep.derive_groups(LOAD(ep.CFG_V7), LOAD(ep.CFG_LEAN_V16))
    for prev, cur in zip(order, order[1:], strict=False):
        a, b = flat_cfg(chain[prev]), flat_cfg(chain[cur])
        changed = {k for k in set(a) | set(b) if a.get(k, "∅") != b.get(k, "∅")}
        group = cur.removeprefix("e03_f_")
        assert changed == set(fwd[group]), f"{cur}: 바뀐 키가 정확히 한 그룹이어야 한다"
        assert chain[cur].vs == prev
    # 끝점 == lean(+D1): 이름을 뺀 모든 해석 키가 같다
    end, lean = flat_cfg(chain[order[-1]]), flat_cfg(lib["e03_lean_d1"])
    assert {
        k for k in set(end) | set(lean) if end.get(k, "∅") != lean.get(k, "∅") and k != "name"
    } == set()


def test_start_point_is_v7_on_d1_only_data_changed(lib):
    start, v7 = flat_cfg(lib["e03_v7_d1"]), ep.flatten(LOAD(ep.CFG_V7))
    changed = {k for k in set(start) | set(v7) if start.get(k, "∅") != v7.get(k, "∅")}
    assert changed == set(ep.DATA_KEYS)
    assert (
        "brochure-embedding" not in lib["e03_v7_d1"].needs
    )  # 신규 임베딩 불필요(기존 D1 색인 재사용)


def test_reverse_arms_revert_one_group_from_lean_and_nothing_else(lib):
    _, rev, _ = ep.derive_groups(LOAD(ep.CFG_V7), LOAD(ep.CFG_LEAN_V16))
    base = flat_cfg(lib["e03_lean_d1"])
    for name, _ in ep.GROUPS:
        arm = lib[f"e03_r_{name}"]
        cur = flat_cfg(arm)
        changed = {k for k in set(base) | set(cur) if base.get(k, "∅") != cur.get(k, "∅")}
        assert changed == set(rev[name]) and arm.vs == "e03_lean_d1"
        v7 = ep.flatten(LOAD(ep.CFG_V7))
        for k, v in rev[name].items():
            assert (k not in cur) if v == ep.REMOVE else cur[k] == v7[k]


def test_v7_page_arm_is_data_axis_only_and_excludes_brochure_items(lib):
    arm = lib["e03_v7_page"]
    a, b = flat_cfg(arm), flat_cfg(lib["e03_v7_d1"])
    assert {k for k in set(a) | set(b) if a.get(k) != b.get(k)} == set(ep.DATA_KEYS)
    assert "v7-page-data" in arm.needs and arm.couples  # 결합·한계가 표시돼 있다
    rows = {
        "max30": [
            {
                "qid": "A",
                "category": "x",
                "question": "q",
                "gold_evidence": [{"document_id": "bro_inkjet_t830", "page": 1}],
            },
            {
                "qid": "B",
                "category": "x",
                "question": "q2",
                "gold_evidence": [{"document_id": "laser_ko", "page": 1}],
            },
            {"qid": "N", "category": "no_evidence", "question": "q3", "gold_evidence": []},
        ]
    }
    assert needs_brochure(rows["max30"][0]) and not needs_brochure(rows["max30"][1])
    entries, excluded = build_entries(
        ["e03_v7_page", "e03_v7_d1"],
        rows,
        phase="full",
        screen_sets="",
        draws=1,
        sample=lambda r, n: r[:n],
        arms=lib,
    )
    by = {e.arm: e.qids for e in entries}
    assert by["e03_v7_page"] == ("B", "N") and by["e03_v7_d1"] == ("A", "B", "N")
    assert excluded == {"e03_v7_page": ["A"]}


def test_every_arm_documents_what_changes_and_couplings_for_ladder_steps(lib):
    for name, arm in lib.items():
        if arm.group.startswith("e03") and name not in ("e03_v7_d1", "e03_lean_d1", "e03_v7_page"):
            assert arm.changes and arm.vs and arm.couples, name
    assert lib["e03_f_verify"].couples and "prompt" in lib["e03_f_verify"].couples[0]


# ───────────── 기존 하네스 호환·CX·E-04 ─────────────
def test_legacy_and_cx_arms_keep_old_semantics(lib):
    assert lib["v17"].pipe == {"prompt": "v17_subq_safe"} and lib["coverage"].pipe == {
        "coverage": True
    }
    assert lib["subq_hint"].pipe == {"hint": True}
    assert lib["cxall"].pipe == {"prompt": "v16_cx", "partial": True, "order": "first_last"}
    from exp_day5.final_live import ARMS

    assert ARMS["cx"] == {"prompt": "v16_cx"} and ARMS["v16"] == {}


def test_e04_arms_differ_from_base_by_one_policy_element(lib):
    base = lib["e04_base"]
    assert not base.pipe and not base.overrides
    assert lib["e04_cx"].pipe == {"prompt": "v16_cx"} and lib["e04_kp"].pipe == {"partial": True}
    assert lib["e04_tri"].overrides == {"optimization.reasoning.partial_facts": True}
    assert lib["e04_cx_kp"].couples  # 결합 필요 표시


# ───────────── 설정 도구 ─────────────
def test_apply_overrides_remove_and_no_mutation():
    base = {"a": {"b": 1, "c": 2}, "d": 3}
    out = ep.apply_overrides(base, {"a.b": 9, "a.c": ep.REMOVE, "x.y": 1})
    assert out == {"a": {"b": 9}, "d": 3, "x": {"y": 1}} and base == {"a": {"b": 1, "c": 2}, "d": 3}


def test_resolve_arm_config_finds_assets_in_asset_roots(tmp_path):
    (tmp_path / "data" / "processed").mkdir(parents=True)
    f = tmp_path / "data" / "processed" / "chunks_sub400o3p_tf_af_bro_v3_d1.jsonl"
    f.write_text("{}", encoding="utf-8")
    arm = ep.Arm("t", "x", base_config=ep.CFG_LEAN_V16, overrides=ep.D1)
    cfg = ep.resolve_arm_config(arm, LOAD, [tmp_path])
    assert Path(cfg["data"]["chunks"]) == f  # cwd 에 없던 상대경로가 asset root 의 절대경로로
    assert (
        cfg["data"]["index_dir"] == ep.D1["data.index_dir"]
    )  # 어디에도 없으면 그대로(점검에서 MISSING 으로 잡힌다)


def test_fingerprint_changes_with_overrides_and_pipe_but_not_with_asset_root(tmp_path):
    a1 = ep.Arm("a", "x", base_config=ep.CFG_LEAN_V16, overrides=ep.D1)
    a2 = ep.Arm("a", "x", base_config=ep.CFG_LEAN_V16, overrides=ep.D1, pipe={"partial": True})
    a3 = ep.Arm("a", "x", base_config=ep.CFG_LEAN_V16, overrides={**ep.D1, "top_k_final": 6})
    f = {ep.arm_fingerprint(a, LOAD) for a in (a1, a2, a3)}
    assert len(f) == 3 and ep.arm_fingerprint(a1, LOAD) == ep.arm_fingerprint(a1, LOAD)


# ───────────── 사전 점검(데이터·색인) ─────────────
def make_assets(tmp, dim=1536, chunks="data/processed/chunks_x.jsonl", content="{}"):
    c = tmp / chunks
    c.parent.mkdir(parents=True, exist_ok=True)
    c.write_text(content, encoding="utf-8")
    i = tmp / "idx"
    i.mkdir(exist_ok=True)
    (i / "index_meta.json").write_text(json.dumps({"dimension": dim}), encoding="utf-8")
    return {"data": {"chunks": str(c), "index_dir": str(i)}}


def test_verify_inputs_ready_missing_and_mismatch(tmp_path):
    assert ep.verify_inputs(make_assets(tmp_path))["status"] == "READY"
    cfg = make_assets(tmp_path, dim=768)
    r = ep.verify_inputs(cfg)
    assert r["status"] == "MISMATCH" and "차원" in r["problems"][0]
    missing = {
        "data": {"chunks": str(tmp_path / "none.jsonl"), "index_dir": str(tmp_path / "noidx")}
    }
    r = ep.verify_inputs(missing)
    assert r["status"] == "MISSING" and len(r["problems"]) == 2
    # 알려진 D1 파일명인데 내용(SHA)이 다르면 MISMATCH
    bad = make_assets(
        tmp_path / "d1",
        chunks="data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl",
        content="tampered",
    )
    r = ep.verify_inputs(bad)
    assert r["status"] == "MISMATCH" and any("청크 SHA" in p for p in r["problems"])


def test_verify_inputs_facts_and_brochure_blocker(tmp_path):
    cfg = make_assets(tmp_path)
    cfg["optimization"] = {"selector": {"facts": str(tmp_path / "nofacts.jsonl")}}
    assert any("facts" in p for p in ep.verify_inputs(cfg, ("facts",))["problems"])
    r = ep.verify_inputs(make_assets(tmp_path / "b"), ("brochure-embedding",))
    assert any(p.startswith("BLOCKED") for p in r["problems"])


# ───────────── 추정 ─────────────
def entries():
    return [
        ep.PlanEntry("lean", "s", ("q1", "q2", "q3", "q4"), 1),
        ep.PlanEntry("heavy", "s", ("q1", "q2"), 1),
    ]


ITEMS = {
    "s": {
        "q1": {"answerable": True},
        "q2": {"answerable": True},
        "q3": {"answerable": False},
        "q4": {"answerable": True},
    }
}
CFGS = {
    "lean": {"max_retries": 1, "optimization": {"rewrite": {"enabled": True}}},
    "heavy": {
        "max_retries": 1,
        "optimization": {
            "rewrite": {"enabled": True},
            "llm_rerank": {"enabled": True},
            "verify": {"enabled": True},
        },
    },
}


def test_chat_calls_follow_config_stages_and_retries(lib):
    assert ep.chat_calls_per_question(CFGS["lean"]) == (2.0, 4.0)
    assert ep.chat_calls_per_question(CFGS["heavy"]) == (4.0, 8.0)
    assert ep.family_of(CFGS["heavy"]) == "v7" and ep.family_of(CFGS["lean"]) == "lean"
    v7, lean = LOAD(ep.CFG_V7), LOAD(ep.CFG_LEAN_V16)
    assert ep.chat_calls_per_question(v7)[0] == 4.0 and ep.chat_calls_per_question(lean)[0] == 2.0


def test_estimate_plan_totals_remaining_questions_and_judge_bounds(tmp_path):
    est = ep.estimate_plan(entries(), CFGS, ITEMS)
    lean, heavy = est["rows"]
    assert (
        lean["questions_remaining"] == 4
        and lean["chat_calls_typical"] == 8
        and lean["chat_calls_max"] == 16
    )
    assert lean["embedding_calls_max"] == 4 * 5 * 2 and lean["judge_calls_typical"] == 3  # 정답형 3
    assert lean["judge_calls_max"] == 3 * 2 * 2  # 채점 재시도 2 × 클라이언트 재시도(1+1)
    assert heavy["chat_calls_typical"] == 8 and heavy["family"] == "v7"
    assert (
        heavy["cost_usd_typical"] > lean["cost_usd_typical"] / 2
    )  # v7 계열 가정 프로파일은 더 비싸다
    t = est["totals"]
    assert (
        t["questions"] == 6
        and t["chat_calls_max"] == lean["chat_calls_max"] + heavy["chat_calls_max"]
    )
    assert t["cost_usd_assumed_max"] >= t["cost_usd_typical"] * 2
    assert (
        "v7" in est["assumptions"]["profiles"]
        and "ASSUMPTION" in est["assumptions"]["profiles"]["v7"]["basis"]
    )
    assert "table" not in est and ep.summarize_plan_table(est).count("\n") == 3


def test_estimate_subtracts_questions_already_done_in_out_dir(tmp_path):
    d = tmp_path / "lean" / "s" / "r1"
    d.mkdir(parents=True)
    d.joinpath("records.jsonl").write_text(
        json.dumps({"qid": "q1"}) + "\n" + json.dumps({"qid": "q2"}) + "\n", encoding="utf-8"
    )
    est = ep.estimate_plan(entries(), CFGS, ITEMS, out_dir=tmp_path)
    assert est["rows"][0]["questions_remaining"] == 2 and est["rows"][0]["questions_total"] == 4


def test_estimate_uses_measured_reference_profile_when_given(tmp_path):
    d = tmp_path / "ref"
    d.mkdir()
    rec = {
        "llm_calls": [
            {
                "model": "g",
                "purpose": "generate",
                "input_tokens": 1000,
                "output_tokens": 100,
                "cost_usd": 0.01,
            },
            {"model": "text-embedding-3-small", "input_tokens": 10, "cost_usd": 0.0},
        ]
    }
    d.joinpath("records.jsonl").write_text(
        json.dumps(rec) + "\n" + json.dumps(rec) + "\n", encoding="utf-8"
    )
    prof = ep.reference_profile([d])
    assert (
        prof["chat_typical"] == 1
        and prof["embedding_typical"] == 1
        and prof["cost_typical"] == 0.01
    )
    est = ep.estimate_plan(entries()[:1], CFGS, ITEMS, profiles={"lean": prof})
    assert est["rows"][0]["cost_usd_typical"] == pytest.approx(
        4 * 0.01 + 3 * ep.JUDGE_PROFILE["cost_per_call"], abs=1e-4
    )
    with pytest.raises(ValueError):
        ep.reference_profile([tmp_path / "nowhere"])


def test_judge_cache_hits_reduce_judge_estimate():
    est = ep.estimate_plan(entries()[:1], CFGS, ITEMS, judge_cache_hits={"lean/s/r1": 2})
    assert est["rows"][0]["judge_calls_typical"] == 1


def test_plan_hash_binds_arms_qids_sets_and_contract():
    e = entries()
    base = ep.plan_sha256(e, {"lean": "f1", "heavy": "f2"}, {"s": "h"}, {"c": 1})
    assert base == ep.plan_sha256(list(e), {"lean": "f1", "heavy": "f2"}, {"s": "h"}, {"c": 1})
    assert base != ep.plan_sha256(e[:1], {"lean": "f1"}, {"s": "h"}, {"c": 1})
    assert base != ep.plan_sha256(e, {"lean": "f1", "heavy": "CHANGED"}, {"s": "h"}, {"c": 1})
    assert base != ep.plan_sha256(e, {"lean": "f1", "heavy": "f2"}, {"s": "h2"}, {"c": 1})
    assert base != ep.plan_sha256(e, {"lean": "f1", "heavy": "f2"}, {"s": "h"}, {"c": 2})
    assert base != ep.plan_sha256(
        [ep.PlanEntry("lean", "s", ("q1",), 1)] + e[1:],
        {"lean": "f1", "heavy": "f2"},
        {"s": "h"},
        {"c": 1},
    )


def test_judge_cache_misses_uses_new_contract_identity_without_calling(tmp_path):
    from unittest.mock import patch

    from exp_day5 import llm_grade

    it = {"qid": "q1", "question": "Q", "answerable": True, "gold_answer": "a", "key_facts": ["a"]}
    with patch("brag.config.load_config", return_value={"generation": {"model": "m"}}):
        g = llm_grade.Grader("x", tmp_path / "c.jsonl", offline=True)
    recs = {
        "q1": {"status": "answered", "answer": "alpha"},
        "q2": {"status": "insufficient_evidence", "answer": ""},
    }
    assert ep.judge_cache_misses({"q1": it, "q2": it | {"qid": "q2"}}, recs, g) == (
        1,
        1,
    )  # 새 계약 Miss
    g.cache[g.identity(it, "alpha")] = {"answer_score": 1.0}
    assert ep.judge_cache_misses({"q1": it}, recs, g) == (1, 0)
    with pytest.raises(LLMError, match="offline"):  # offline 채점기는 호출하면 즉시 실패
        g._grade_one(it, "different")


def test_no_brochure_flag_pairs_all_arms_on_the_same_subset(lib):
    rows = {
        "s": [
            {
                "qid": "A",
                "category": "x",
                "question": "q",
                "gold_evidence": [{"document_id": "bro_laser_l2805", "page": 1}],
            },
            {
                "qid": "B",
                "category": "x",
                "question": "q2",
                "gold_evidence": [{"document_id": "laser_ko", "page": 1}],
            },
        ]
    }
    kw = dict(phase="full", screen_sets="", draws=1, sample=lambda r, n: r[:n], arms=lib)
    plain, _ = build_entries(["e03_v7_d1", "e03_lean_d1"], rows, **kw)
    paired, excluded = build_entries(["e03_v7_d1", "e03_lean_d1"], rows, no_brochure=True, **kw)
    assert [e.qids for e in plain] == [("A", "B")] * 2
    assert [e.qids for e in paired] == [("B",)] * 2 and excluded == {
        "e03_v7_d1": ["A"],
        "e03_lean_d1": ["A"],
    }
