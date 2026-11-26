"""Internal curriculum profiles: no official exam mapping or live calls."""

from __future__ import annotations

import copy
import dataclasses
import json

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_phase2_step2 import candidate as candidate_fixture
from test_lab_phase2_step2 import corpus as corpus_fixture
from test_lab_phase2_step2 import fact as fact_fixture
from test_lab_phase2_step2 import record as record_fixture

from brag.evaluate.lab import cli
from brag.evaluate.lab.allocation import plan_allocation
from brag.evaluate.lab.config import category_counts, difficulty_counts
from brag.evaluate.lab.contracts import CATEGORIES, Difficulty
from brag.evaluate.lab.exam_profiles import (
    PROFILE_IDS,
    ProfileError,
    load_profile_registry,
    preview_profile,
)
from brag.evaluate.lab.profile_pool import load_profile_pool
from brag.evaluate.lab.providers import ResponseQuestion

CONFIG = json.loads(
    r"""{"registry_version":"1.0.0","provenance":"user_provided_lesson_summary_and_internal_proposal","correlation_status":"UNVERIFIED_USER_HYPOTHESIS","question_count":30,"seed":0,"allowed_tags":["basic_qa","instruction_following","semantic_paraphrase","model_disambiguation","table_structure","footnote_exception","chunk_boundary","page_boundary","multi_evidence","procedural_order","conditional_workflow","no_evidence","appropriate_abstention"],"lesson_groups":{"balanced":[],"baseline":[1,2,3],"scale":[4,5,6],"structure":[7,8,9],"workflow":[10,11,12],"integration":[13,14,15],"custom":[]},"system_validation":{"api_contract":"NOT_IMPLEMENTED","tool_arguments":"NOT_IMPLEMENTED","mcp_permissions":"NOT_IMPLEMENTED","memory_restore":"NOT_IMPLEMENTED","workflow_stop":"NOT_IMPLEMENTED","token_usage":"NOT_IMPLEMENTED","latency":"NOT_IMPLEMENTED","cache_policy":"NOT_IMPLEMENTED","agentops":"NOT_IMPLEMENTED"},"profiles":[{"profile_id":"balanced","profile_version":"1.0.0","display_name":"전체 균형 평가","lesson_ids":[],"assessment_theme":"BALANCED","theme_provenance":"INTERNAL_ONLY","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":null,"difficulty_weights":[30,40,30],"focus_tags":["basic_qa","model_disambiguation","appropriate_abstention"]},{"profile_id":"baseline","profile_version":"1.0.0","display_name":"기본 응답·Prompt","lesson_ids":[1,2,3],"assessment_theme":"BASELINE","theme_provenance":"USER_REPORTED_PUBLIC_LABEL","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":[30,20,20,5,5,5,5,10],"difficulty_weights":[30,40,30],"focus_tags":["basic_qa","instruction_following","appropriate_abstention"]},{"profile_id":"scale","profile_version":"1.0.0","display_name":"검색·규모","lesson_ids":[4,5,6],"assessment_theme":"SCALE","theme_provenance":"USER_REPORTED_PUBLIC_LABEL","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":[20,30,5,10,5,15,5,10],"difficulty_weights":[30,40,30],"focus_tags":["semantic_paraphrase","model_disambiguation","multi_evidence"]},{"profile_id":"structure","profile_version":"1.0.0","display_name":"구조·근거","lesson_ids":[7,8,9],"assessment_theme":"STRUCTURE","theme_provenance":"USER_REPORTED_PUBLIC_LABEL","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":[10,15,5,30,5,20,5,10],"difficulty_weights":[30,40,30],"focus_tags":["table_structure","footnote_exception","chunk_boundary","page_boundary"]},{"profile_id":"workflow","profile_version":"1.0.0","display_name":"실행 흐름·상태","lesson_ids":[10,11,12],"assessment_theme":"WORKFLOW","theme_provenance":"INTERNAL_ONLY","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":[5,10,25,10,20,15,10,5],"difficulty_weights":[30,40,30],"focus_tags":["procedural_order","conditional_workflow","appropriate_abstention"]},{"profile_id":"integration","profile_version":"1.0.0","display_name":"품질·통합","lesson_ids":[13,14,15],"assessment_theme":"INTEGRATION","theme_provenance":"INTERNAL_ONLY","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":[10,15,10,15,10,20,5,15],"difficulty_weights":[30,40,30],"focus_tags":["multi_evidence","no_evidence","appropriate_abstention"]},{"profile_id":"custom","profile_version":"1.0.0","display_name":"사용자 지정","lesson_ids":[],"assessment_theme":"CUSTOM","theme_provenance":"INTERNAL_ONLY","provenance":"internal_proposal_based_on_user_summary","verification_status":"INTERNAL_PROPOSAL","category_weights":[15,15,15,15,10,10,10,10],"difficulty_weights":[30,40,30],"focus_tags":[]}]}"""
)


@pytest.fixture
def config_path(tmp_path):
    p = tmp_path / "profiles.yaml"
    p.write_text(json.dumps(CONFIG, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.fixture
def registry(config_path):
    return load_profile_registry(config_path)


@pytest.fixture
def sample_pool():
    corpus = corpus_fixture.__wrapped__()
    fact = fact_fixture.__wrapped__(corpus)
    candidate = candidate_fixture.__wrapped__(corpus, fact)
    return corpus, candidate, record_fixture.__wrapped__(corpus, candidate)


@pytest.mark.parametrize("n", [30, 31, 45, 50, 75, 99, 100])
def test_balanced_compatibility(registry, n):
    c, d = registry.select("balanced", question_count=n).targets()
    assert c == category_counts(n) and d == difficulty_counts(n, Difficulty.MIXED)


@pytest.mark.parametrize("name", PROFILE_IDS)
@pytest.mark.parametrize("n", [30, 50, 100])
def test_profiles_and_reproducibility(registry, name, n):
    a = registry.select(name, question_count=n, seed=9)
    b = registry.select(name, question_count=n, seed=9)
    assert a.targets() == b.targets() and a.fingerprint == b.fingerprint
    assert all(sum(x.values()) == n for x in a.targets())


def test_mapping_and_proposed_scope(registry):
    expected = {
        "baseline": (1, 2, 3),
        "scale": (4, 5, 6),
        "structure": (7, 8, 9),
        "workflow": (10, 11, 12),
        "integration": (13, 14, 15),
    }
    for name, ids in expected.items():
        assert registry.select(name).lesson_ids == ids
    assert registry.correlation_status == "UNVERIFIED_USER_HYPOTHESIS"
    for name in ("workflow", "integration"):
        assert registry.select(name).theme_provenance == "INTERNAL_ONLY"
    assert tuple(registry.select("structure").targets()[0].values()) == (3, 5, 2, 9, 1, 6, 1, 3)


def test_wrong_lesson_mapping(config_path):
    obj = copy.deepcopy(CONFIG)
    obj["profiles"][1]["lesson_ids"] = [7, 8, 9]
    config_path.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile_registry(config_path)


@pytest.mark.parametrize("version", ["", None, 1, "1", "0.1.0", "bad"])
def test_bad_version(registry, version):
    with pytest.raises(ValueError):
        dataclasses.replace(registry.select("baseline"), profile_version=version)


@pytest.mark.parametrize("name", ["official", "unknown", "", None])
def test_bad_id(registry, name):
    with pytest.raises(ProfileError):
        registry.select(name)


@pytest.mark.parametrize(
    "value",
    [
        [],
        [100] * 8,
        [-1, 1, 0, 0, 0, 0, 0, 100],
        [True, 0, 0, 0, 0, 0, 0, 99],
        [12.5] * 8,
        [0] * 8,
        [99, 0, 0, 0, 0, 0, 0, 0],
    ],
)
def test_bad_ratios(registry, value):
    with pytest.raises(ProfileError):
        registry.select("custom", category_weights=tuple(value))


@pytest.mark.parametrize("n", [29, 101, True, 30.0])
def test_bad_count(registry, n):
    with pytest.raises(ProfileError):
        registry.select("balanced", question_count=n)


@pytest.mark.parametrize("seed", [True, -1, 1.5])
def test_bad_seed(registry, seed):
    with pytest.raises(ProfileError):
        registry.select("balanced", seed=seed)


def test_custom_weights_and_fingerprint(registry):
    base = registry.select("balanced")
    p = registry.select(
        "balanced",
        question_count=45,
        seed=42,
        category_weights=(100, 0, 0, 0, 0, 0, 0, 0),
        difficulty_weights=(0, 100, 0),
        focus_tags=("chunk_boundary",),
    )
    assert p.profile_id == "custom" and p.verification_status == "USER_CONFIGURED"
    assert p.targets()[0]["single_spec"] == 45 and p.targets()[1] == {"하": 0, "중": 45, "상": 0}
    assert p.fingerprint != base.fingerprint
    assert registry.select("balanced", difficulty_weights=(0, 100, 0)).targets()[
        0
    ] == category_counts(30)


def test_bad_focus_or_official_status(registry):
    for tags in (("unknown",), ("basic_qa", "basic_qa")):
        with pytest.raises(ProfileError):
            registry.select("structure", focus_tags=tags)
    with pytest.raises(ProfileError):
        dataclasses.replace(registry.select("scale"), verification_status="OFFICIAL")


def test_no_approval_tag_assignment_or_leak(registry, sample_pool):
    corpus, item, record = sample_pool
    before = dataclasses.asdict(item)
    p = registry.select("structure", focus_tags=("chunk_boundary", "table_structure"))
    result = preview_profile(
        registry, p, corpus=corpus, candidates=(item,), source_records=(record,)
    )
    assert result["structure_validated"] == result["source_supported"] == 1
    assert (
        result["gold_approved"] == 0
        and result["allocation"]["category_shortfall"]["single_spec"] == 2
    )
    assert not result["allocation"]["can_construct"] and not result["profile_can_construct"]
    assert result["focus_tags"]["chunk_boundary"]["status"] == "REVIEW_REQUIRED"
    assert not result["run_executed"] and dataclasses.asdict(item) == before
    assert all(s == "NOT_IMPLEMENTED" for s in result["system_validation"].values())
    assert result["generator_status"]["single_spec"] == "IMPLEMENTED"
    assert result["generator_status"]["qsg"] == "IMPLEMENTED"
    assert {f.name for f in dataclasses.fields(ResponseQuestion)} == {"qid", "question"}
    assert "expected_answer" not in json.dumps(result)


def test_structure_is_not_source_validation(registry, sample_pool):
    corpus, item, _ = sample_pool
    result = preview_profile(
        registry, registry.select("baseline"), corpus=corpus, candidates=(item,)
    )
    assert (
        result["structure_validated"] == 1
        and result["source_supported"] == result["gold_approved"] == 0
    )


def test_target_override_guard():
    with pytest.raises(ValueError):
        plan_allocation(30, Difficulty.MIXED, (), None, category_targets={"single_spec": 30})
    with pytest.raises(ValueError):
        plan_allocation(
            30,
            Difficulty.MIXED,
            (),
            None,
            category_targets={c: 0 for c in CATEGORIES},
            difficulty_targets={"하": 10, "중": 10, "상": 10},
        )


def test_pool_roundtrip_and_input_metadata(tmp_path, sample_pool):
    corpus, item, record = sample_pool
    p = tmp_path / "pool.json"
    obj = {
        "corpus": dataclasses.asdict(corpus),
        "candidates": [dataclasses.asdict(item)],
        "source_records": [dataclasses.asdict(record)],
    }
    p.write_text(json.dumps(obj), encoding="utf-8")
    assert load_profile_pool(p) == (corpus, (item,), (record,))
    obj["candidates"][0]["question"]["profile_id"] = "structure"
    p.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile_pool(p)


def test_pool_forbidden_origin(tmp_path, sample_pool):
    corpus, item, record = sample_pool
    p = tmp_path / "pool.json"
    obj = {
        "corpus": dataclasses.asdict(corpus),
        "candidates": [dataclasses.asdict(item)],
        "source_records": [dataclasses.asdict(record)],
    }
    obj["candidates"][0]["sidecar"]["provenance"]["origin"] = "official_hidden"
    p.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile_pool(p)


def test_cli_preview_only(config_path, capsys, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("must not run")

    monkeypatch.setattr(cli, "start_run", forbidden)
    code = cli.main(
        [
            "profile-preview",
            "--profiles-config",
            str(config_path),
            "--profile",
            "structure",
            "--mode",
            "standard",
            "--focus-tags",
            "chunk_boundary",
        ]
    )
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert (
        data["allocation"]["requested"] == 50 and data["preview_only"] and not data["run_executed"]
    )
    assert data["execution_status"] == "BLOCKED_INCOMPLETE_OR_UNAPPROVED"


@pytest.mark.parametrize(
    "extra",
    [
        ["--profile", "unknown"],
        ["--questions", "29"],
        ["--category-weights", "1,2"],
        ["--difficulty", "high", "--difficulty-weights", "30,40,30"],
        ["--focus-tags", "unknown"],
    ],
)
def test_cli_invalid_config(config_path, extra, capsys):
    assert (
        cli.main(["profile-preview", "--profiles-config", str(config_path), *extra])
        == cli.EXIT_CONFIG
    )
    assert "profile_configuration_or_pool_invalid" in capsys.readouterr().err


def test_zero_target_is_not_a_shortfall_reason(registry):
    p = registry.select("custom", category_weights=(100, 0, 0, 0, 0, 0, 0, 0))
    result = preview_profile(registry, p)
    assert not any("GENERATOR_NOT_IMPLEMENTED" in r for r in result["allocation"]["reasons"])
    assert result["generator_status"]["qsg"] == "IMPLEMENTED"


def test_immutable_profile_weights(registry):
    p = registry.select("structure")
    with pytest.raises(ProfileError):
        dataclasses.replace(p, category_weights=list(p.category_weights))
    with pytest.raises(ProfileError):
        dataclasses.replace(p, difficulty_weights=[30, 40, 30])


def test_cli_existing_pool_count_and_no_run(
    config_path, tmp_path, sample_pool, capsys, monkeypatch
):
    corpus, item, record = sample_pool
    p = tmp_path / "pool.json"
    p.write_text(
        json.dumps(
            {
                "corpus": dataclasses.asdict(corpus),
                "candidates": [dataclasses.asdict(item)],
                "source_records": [dataclasses.asdict(record)],
            }
        ),
        encoding="utf-8",
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("run must not execute")

    monkeypatch.setattr(cli, "start_run", forbidden)
    assert (
        cli.main(
            [
                "profile-preview",
                "--profiles-config",
                str(config_path),
                "--profile",
                "custom",
                "--category-weights",
                "100,0,0,0,0,0,0,0",
                "--pool-data",
                str(p),
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert (
        data["generated_candidates"] == data["structure_validated"] == data["source_supported"] == 1
    )
    assert data["gold_approved"] == 0 and not data["run_executed"]


def test_lecture_document_is_not_brother_corpus(tmp_path, sample_pool):
    corpus, item, record = sample_pool
    p = tmp_path / "pool.json"
    obj = {
        "corpus": dataclasses.asdict(corpus),
        "candidates": [dataclasses.asdict(item)],
        "source_records": [dataclasses.asdict(record)],
    }
    obj["corpus"]["documents"][0]["document_id"] = "LESSON-01"
    p.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile_pool(p)


@pytest.mark.parametrize("kind", ["correlation", "system"])
def test_unverified_policy_cannot_be_declared_complete(config_path, kind):
    obj = copy.deepcopy(CONFIG)
    if kind == "correlation":
        obj["correlation_status"] = "OFFICIAL_CONFIRMED"
    else:
        obj["system_validation"]["mcp_permissions"] = "SUCCESS"
    config_path.write_text(json.dumps(obj), encoding="utf-8")
    with pytest.raises(ProfileError):
        load_profile_registry(config_path)
