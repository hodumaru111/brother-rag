"""Only synthetic fixtures are approved; real Gold remains disabled."""

from __future__ import annotations

import copy
import dataclasses
import json

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_exam_profiles import CONFIG

from brag.evaluate.lab.config import LabConfig, StopConditions
from brag.evaluate.lab.contracts import Difficulty, Mode, PublicQuestion
from brag.evaluate.lab.corpus import digest
from brag.evaluate.lab.engine import IntegrityError, resume_run, start_run
from brag.evaluate.lab.exam_freeze import (
    SCOPE,
    FreezeError,
    approve_fixture,
    block_real_freeze,
    build_fixture,
    exam_reference,
    freeze_fixture,
    read_pinned,
    verify_fixture,
    verify_frozen,
    verify_review,
    write_new,
    zero_mock_profile,
)
from brag.evaluate.lab.exam_profiles import PROFILE_IDS, load_profile_registry
from brag.evaluate.lab.frozen_provider import FrozenExamProvider, read_frozen_export, run_frozen
from brag.evaluate.lab.review import ReviewStatus, review_transition_allowed


@pytest.fixture
def registry(tmp_path):
    p = tmp_path / "profiles.yaml"
    p.write_text(json.dumps(CONFIG), encoding="utf-8")
    return load_profile_registry(p)


@pytest.fixture
def draft(registry):
    return build_fixture(
        registry.select("balanced", focus_tags=()),
        Difficulty.MIXED,
        exam_id="fixture-test",
        exam_version="1.0.0",
    )


def policy_for(value):
    return {
        "policy_id": "test-only-v1",
        "scope": SCOPE,
        "corpus_fingerprint": value["corpus_fingerprint"],
        "authorized_reviewers": ["TEST:unit"],
        "status": "TEST_ONLY_NOT_TEAM_APPROVAL",
    }


def approve(value):
    return approve_fixture(
        value,
        policy_for(value),
        reviewer="TEST:unit",
        reason="test fixture only",
        timestamp="2026-11-25T18:00:00+09:00",
    )


@pytest.fixture
def frozen(tmp_path, draft):
    review = approve(draft)
    review_sha = write_new(tmp_path / "review.json", review)
    value = freeze_fixture(draft, review, review_file_sha256=review_sha)
    path = tmp_path / "frozen.json"
    sha = write_new(path, value)
    return path, sha, value


def fake_root(tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    return root


@pytest.mark.parametrize("name", PROFILE_IDS)
@pytest.mark.parametrize("n", [30, 50, 100])
def test_profile_counts_freeze_compatibility(registry, name, n, tmp_path):
    fixture = build_fixture(
        registry.select(name, question_count=n, focus_tags=()),
        Difficulty.MIXED,
        exam_id="profile-fixture",
        exam_version="1.0.0",
    )
    review = approve(fixture)
    sha = write_new(tmp_path / f"{name}-{n}.json", review)
    value = freeze_fixture(fixture, review, review_file_sha256=sha)
    items, gold = verify_frozen(value)
    assert len(items) == len(gold) == n
    assert value["profile"]["profile_id"] == name
    assert (
        value["profile_fingerprint"]
        == registry.select(name, question_count=n, focus_tags=()).fingerprint
    )
    assert value["held_out_status"] == "NOT_VERIFIED"


def test_state_transitions_reused():
    assert review_transition_allowed(ReviewStatus.DRAFT, ReviewStatus.AUTO_VALIDATED)
    assert not review_transition_allowed(ReviewStatus.DRAFT, ReviewStatus.APPROVED)
    assert not review_transition_allowed(ReviewStatus.REJECTED, ReviewStatus.APPROVED)
    assert not review_transition_allowed("DRAFT", ReviewStatus.AUTO_VALIDATED)


@pytest.mark.parametrize(
    "change", ["missing", "real_name", "string_authority", "wrong_corpus", "team_status"]
)
def test_name_alone_is_not_approval(draft, change):
    policy = policy_for(draft)
    reviewer = "TEST:unit"
    if change == "missing":
        policy = {}
    elif change == "real_name":
        policy["authorized_reviewers"] = ["human"]
        reviewer = "human"
    elif change == "string_authority":
        policy["authorized_reviewers"] = "TEST:unit"
    elif change == "wrong_corpus":
        policy["corpus_fingerprint"] = "f" * 64
    else:
        policy["status"] = "TEAM_APPROVED"
    with pytest.raises(ValueError):
        approve_fixture(
            draft,
            policy,
            reviewer=reviewer,
            reason="not authorized",
            timestamp="2026-11-25T18:00:00+09:00",
        )


def test_timezone_and_reason(draft):
    for reason, ts in (("", "2026-11-25T18:00:00+09:00"), ("x", "2026-11-25T18:00:00")):
        with pytest.raises(ValueError):
            approve_fixture(
                draft, policy_for(draft), reviewer="TEST:unit", reason=reason, timestamp=ts
            )


@pytest.mark.parametrize(
    "field",
    [
        "question_fingerprint",
        "gold_fingerprint",
        "evidence_fingerprint",
        "status",
        "question_version",
        "gold_version",
        "reviewer",
        "history",
    ],
)
def test_review_record_tampering(draft, field):
    review = approve(draft)
    bad = copy.deepcopy(review)
    bad["records"][0][field] = "changed"
    with pytest.raises((ValueError, TypeError)):
        verify_review(draft, bad)


@pytest.mark.parametrize("change", ["question", "gold", "evidence", "model", "profile", "version"])
def test_post_approval_changes_rejected(draft, change):
    review = approve(draft)
    bad = copy.deepcopy(draft)
    if change in ("question", "model"):
        bad["items"][0]["question"] += " changed model"
    elif change == "gold":
        bad["gold"][0]["expected_value"] = "wrong"
    elif change == "evidence":
        bad["gold"][0]["gold_evidence"] = ["invalid-page"]
    elif change == "profile":
        bad["profile"]["seed"] += 1
    else:
        bad["exam_version"] = "2.0.0"
    with pytest.raises(ValueError):
        freeze_fixture(bad, review, review_file_sha256="e" * 64)


def test_real_source_not_test_approvable(draft):
    value = copy.deepcopy(draft)
    value["scope"] = "BROTHER_OFFICIAL"
    with pytest.raises(ValueError):
        approve(value)
    with pytest.raises(FreezeError):
        block_real_freeze({"allocation": {"can_construct": False}})
    with pytest.raises(FreezeError):
        block_real_freeze({"allocation": {"can_construct": True}})


def test_frozen_pin_and_immutable_write(frozen):
    p, sha, _ = frozen
    read_pinned(p, sha)
    with pytest.raises(FileExistsError):
        write_new(p, {"x": "overwrite"})
    raw = p.read_bytes()
    p.write_bytes(raw + b" ")
    with pytest.raises(FreezeError):
        read_pinned(p, sha)


def test_new_regression_and_replay(frozen, draft, tmp_path):
    p, sha, value = frozen
    before = p.read_bytes()
    for kind in ("REGRESSION", "REPLAY"):
        ref = exam_reference(p, sha, kind)
        assert ref["exam_sha256"] == value["exam_sha256"] and ref["file_sha256"] == sha
    assert p.read_bytes() == before
    for kind in ("MIXED", "WEAKNESS"):
        with pytest.raises(FreezeError):
            exam_reference(p, sha, kind)
    with pytest.raises(FreezeError, match="overlaps"):
        freeze_fixture(
            draft,
            approve(draft),
            review_file_sha256=write_new(tmp_path / "catalog-review.json", approve(draft)),
            regression_exams=(value,),
        )


def test_unknown_fields_and_unreviewed_tags(draft, registry, tmp_path):
    bad = copy.deepcopy(draft)
    bad["official_hidden"] = "not accepted"
    with pytest.raises(FreezeError):
        verify_fixture(bad)
    tagged = build_fixture(
        registry.select("structure"), Difficulty.MIXED, exam_id="tagged", exam_version="1"
    )
    with pytest.raises(FreezeError, match="focus_tags"):
        freeze_fixture(
            tagged,
            approve(tagged),
            review_file_sha256=write_new(tmp_path / "tag-review.json", approve(tagged)),
        )


def test_full_engine_and_verified_export(frozen, tmp_path):
    p, sha, value = frozen
    root = fake_root(tmp_path)
    result = run_frozen(p, sha, run_id="frozen-complete", repo_root=root, emit=lambda _: None)
    assert result.status == "completed" and result.processed_now == 30
    assert read_frozen_export(result.out_dir) is not None
    assert (
        json.loads((result.out_dir / "frozen_exam.json").read_text(encoding="utf-8"))["exam_sha256"]
        == value["exam_sha256"]
    )
    grades = [
        json.loads(s)
        for s in (result.out_dir / "grades.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(grades) == 30 and {g["outcome"] for g in grades} == {"CORRECT"}


def test_resume_does_not_regenerate(frozen, tmp_path):
    p, sha, _ = frozen
    root = fake_root(tmp_path)
    first = run_frozen(
        p,
        sha,
        run_id="frozen-resume",
        stop=StopConditions(stop_after=7),
        repo_root=root,
        emit=lambda _: None,
    )
    assert first.status == "stopped_early" and first.processed_now == 7
    second = resume_run("frozen-resume", repo_root=root, emit=lambda _: None)
    assert second.status == "completed" and second.processed_now == 23
    assert read_frozen_export(second.out_dir) is not None


def test_run_local_snapshot_tamper_blocks_resume(frozen, tmp_path):
    p, sha, _ = frozen
    root = fake_root(tmp_path)
    first = run_frozen(
        p,
        sha,
        run_id="frozen-tamper",
        stop=StopConditions(stop_after=1),
        repo_root=root,
        emit=lambda _: None,
    )
    snap = first.out_dir / "frozen_exam.json"
    snap.write_bytes(snap.read_bytes() + b" ")
    with pytest.raises(IntegrityError):
        resume_run("frozen-tamper", repo_root=root, emit=lambda _: None)
    with pytest.raises(ValueError):
        read_frozen_export(first.out_dir)


def test_config_and_live_adapter_block(frozen, tmp_path):
    p, sha, _ = frozen
    root = fake_root(tmp_path)
    provider = FrozenExamProvider(p, sha)
    bad = LabConfig(run_id="bad", mode=Mode.CUSTOM, questions=30, seed=99, reuse_exam=True)
    with pytest.raises(FreezeError):
        start_run(bad, repo_root=root, frozen_provider=provider)

    class NotMock:
        is_mock = False

        def answer(self, *args):
            raise AssertionError("must not execute")

    cfg = dataclasses.replace(bad, seed=0)
    with pytest.raises(ValueError):
        start_run(cfg, repo_root=root, frozen_provider=provider, adapter=NotMock())


def test_adapter_input_has_no_metadata(frozen, tmp_path):
    from brag.evaluate.lab.adapters.mock import MockAdapter

    p, sha, _ = frozen
    root = fake_root(tmp_path)
    seen = []

    class Spy(MockAdapter):
        def answer(self, q, attempt):
            seen.append(set(dataclasses.asdict(q)))
            assert isinstance(q, PublicQuestion)
            return super().answer(q, attempt)

    cfg = LabConfig(
        run_id="metadata",
        mode=Mode.CUSTOM,
        questions=30,
        seed=0,
        reuse_exam=True,
        mock=zero_mock_profile(),
    )
    result = start_run(
        cfg,
        repo_root=root,
        frozen_provider=FrozenExamProvider(p, sha),
        adapter=Spy(zero_mock_profile(), 0),
        emit=lambda _: None,
    )
    assert result.status == "completed"
    assert len(seen) == 30 and all(s == {"qid", "question", "round_index"} for s in seen)


def test_cli_verify_and_invalid_scope(frozen, capsys):
    from brag.evaluate.lab.cli import EXIT_CONFIG, main

    p, sha, _ = frozen
    assert main(["exam-verify", "--exam", str(p), "--sha", sha]) == 0
    assert json.loads(capsys.readouterr().out)["use_kind"] == "REPLAY"
    assert (
        main(["exam-show", "--exam", str(p), "--sha", sha, "--use-kind", "WEAKNESS"]) == EXIT_CONFIG
    )


def test_run_kind_is_persisted_without_changing_exam(frozen, tmp_path):
    from brag.evaluate.lab.storage import Store

    p, sha, value = frozen
    root = fake_root(tmp_path)
    result = run_frozen(
        p, sha, run_id="regression-kind", repo_root=root, use_kind="REGRESSION", emit=lambda _: None
    )
    store = Store(result.out_dir)
    try:
        binding = store.get_meta("frozen_exam_binding")
        assert (
            binding["use_kind"] == "REGRESSION" and binding["exam_sha256"] == value["exam_sha256"]
        )
    finally:
        store.close()


def test_review_receipt_hash_cannot_be_invented(draft):
    with pytest.raises(FreezeError, match="receipt_sha"):
        freeze_fixture(draft, approve(draft), review_file_sha256="a" * 64)


def test_changed_review_with_updated_self_hash_still_fails_receipt(frozen):
    _, _, value = frozen
    changed = copy.deepcopy(value)
    for record in changed["review"]["records"]:
        record["reason"] = "changed reason"
    changed["review_fingerprint"] = digest(changed["review"])
    with pytest.raises(FreezeError, match="receipt_sha"):
        verify_frozen(changed)


def test_standard_export_tamper_blocks_frozen_reader(frozen, tmp_path, monkeypatch, capsys):
    from brag.evaluate.lab import exam_commands
    from brag.evaluate.lab.cli import EXIT_CONFIG, main
    from brag.evaluate.lab.export import ExportNotConsumable

    p, sha, _ = frozen
    root = fake_root(tmp_path)
    result = run_frozen(p, sha, run_id="bad-export", repo_root=root, emit=lambda _: None)
    response = result.out_dir / "responses.jsonl"
    response.write_bytes(response.read_bytes() + b" ")
    with pytest.raises(ExportNotConsumable):
        read_frozen_export(result.out_dir)
    monkeypatch.setattr(exam_commands, "find_repo_root", lambda: root)
    assert main(["exam-export-verify", "--run-id", "bad-export"]) == EXIT_CONFIG
    assert "exam_management_invalid" in capsys.readouterr().err
