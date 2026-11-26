"""Focused tests for the Evaluation Lab web UI logic (no Streamlit, no network, no API calls)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "competition_mvp" / "ui"))
import lab_ui as L  # noqa: E402


def doc(label, **over):
    cond = {
        "exam_sha256": "e",
        "gold_sha256": "g",
        "policy_fingerprint": "p",
        "repeats": 1,
        "chunks_sha256": "c",
        "index_version": "i",
        "code_sha": "s",
        "config_fingerprint": "f",
        "question_count": 4,
        "gold_version": "v",
        "policy_id": "x",
        "policy_version": "1",
    }
    cond.update(over.pop("cond", {}))
    return {
        "schema": L.EXPORT_SCHEMA,
        "label": label,
        "complete": over.pop("complete", True),
        "conditions": cond,
        "questions": [],
    }


def test_docs_and_tests_only_pr_is_not_rag_candidate():
    assert L.classify_files(["docs/a.md", "tests/test_x.py"])[0] == "DOCS_OR_TESTS_ONLY"
    assert L.classify_files(["src/brag/pipeline.py"])[0] == "RAG_CANDIDATE"
    assert L.classify_files(["af_ultimate/live.py"])[0] == "RAG_CANDIDATE"
    assert L.classify_files(["src/brag/evaluate/lab/cli.py"])[0] != "RAG_CANDIDATE"


def test_comparability_blocks_different_exam_gold_policy_repeats_or_incomplete():
    assert L.comparability(
        [doc("a"), doc("b", cond={"code_sha": "other", "config_fingerprint": "other"})]
    )[0]
    for key, val in (
        ("exam_sha256", "x"),
        ("gold_sha256", "x"),
        ("policy_fingerprint", "x"),
        ("repeats", 2),
    ):
        ok, why = L.comparability([doc("a"), doc("b", cond={key: val})])
        assert not ok and any(key in w for w in why)
    ok, why = L.comparability([doc("a"), doc("b", complete=False)])
    assert not ok and any("미완료" in w for w in why)
    assert not L.comparability([doc("a")])[0]


def test_corpus_difference_needs_explicit_override():
    a, b = doc("a"), doc("b", cond={"chunks_sha256": "other"})
    assert not L.comparability([a, b])[0]
    assert L.comparability([a, b], allow_corpus_diff=True)[0]


def test_exam_options_reflect_cli_limits():
    assert L.exam_options(2) == []
    assert L.exam_options(4) == [3, 4]
    assert ("정규", 30) in L.exam_options(30) and ("정규", 50) not in L.exam_options(30)


def test_blind_banks_live_outside_git_and_gold_needs_review_file():
    entries = L.bank_entries()
    assert any(e["blind"] for e in entries.values())
    for e in entries.values():
        if e["blind"]:
            assert str(L.BLIND_DIR) in e["bank"]
            if not e["available"]:
                assert L.bank_paths([k for k, v in entries.items() if v is e][0]) == (
                    None,
                    None,
                    None,
                )
    smoke = entries[L.SMOKE4_LABEL]
    assert L.gold_status(smoke["bank"], None, None)["approved"] is False


def test_all_lesson_profiles_are_exposed_from_existing_registry():
    profs, reg = L.load_profiles()
    assert list(profs) == [
        "balanced",
        "baseline",
        "scale",
        "structure",
        "workflow",
        "integration",
        "custom",
    ]
    assert profs["baseline"]["lesson_ids"] == [1, 2, 3] and profs["integration"]["lesson_ids"] == [
        13,
        14,
        15,
    ]
    assert reg["correlation_status"] == "UNVERIFIED_USER_HYPOTHESIS"
    prev, err = L.profile_preview("structure", 30)
    assert prev and not err and prev["profile"]["profile_id"] == "structure"


def test_breakdown_groups_by_type_and_difficulty():
    rows = [
        {
            "qid": "a",
            "status": "answered",
            "abstained": False,
            "strict_gold_evidence": True,
            "input_tokens": 10,
        },
        {
            "qid": "b",
            "status": "answered",
            "abstained": True,
            "strict_gold_evidence": False,
            "input_tokens": 5,
        },
    ]
    q = {"a": {"type": "single_spec"}, "b": {"type": "no_evidence"}}
    out = L.breakdown(rows, q, "type", {"a": "MATCH_NUMERIC_STRICT"})
    assert out["single_spec"]["numeric_match"] == 1 and out["no_evidence"]["answered"] == 0


def test_pr_relevance_and_config_relationship_need_evidence():
    import discover as D

    def pr(files, title="", body=""):
        return {"title": title, "body": body, "files": [{"path": p} for p in files]}

    assert D.pr_kind(pr(["docs/a.md"])) == "DOCS_OR_TESTS_ONLY"
    assert (
        D.pr_kind(pr(["src/brag/evaluate/lab/cli.py", "scripts/competition_mvp/x.py"]))
        == "EVAL_LAB"
    )
    assert D.pr_kind(pr(["src/brag/pipeline.py"])) == "RAG_CANDIDATE"
    assert D.special_flags(pr(["af_ultimate/live.py"]))
    cfgs = [
        "configs/experiments/B_x_xrr20_k5.yaml",
        "configs/experiments/B_x_xrr20_k5_mx.yaml",
        "configs/base.yaml",
    ]
    p = pr(cfgs[:2], "local rerank", "no names here")
    touched, mentioned = D.candidate_configs(p, cfgs)
    assert touched == cfgs[:2] and mentioned == []
    assert (
        D.recommend_config(p, touched, mentioned)[0] is None
    )  # two candidates, no evidence -> no recommendation
    assert (
        D.recommend_config(p, touched, mentioned, "xrr20_k5_mx")[0] == cfgs[1]
    )  # evidence from another PR
    assert D.recommend_config(pr(cfgs[:1]), cfgs[:1], [])[0] == cfgs[0]  # only one candidate


def test_make_target_refuses_uncommitted_changes_and_missing_index_meta(tmp_path):
    import subprocess
    import sys

    repo = tmp_path / "rag"
    (repo / "src" / "brag").mkdir(parents=True)
    (repo / "configs").mkdir()
    (repo / "src" / "brag" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "brag" / "config.py").write_text(
        "def load_config(p):\n    return {'data': {'chunks': 'c.jsonl', 'index_dir': 'idx'}}\n",
        encoding="utf-8",
    )
    (repo / "configs" / "a.yaml").write_text("x: 1\n", encoding="utf-8")
    for cmd in (
        ["init", "-q"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "i"],
    ):
        subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)
    (repo / "configs" / "a.yaml").write_text("x: 2\n", encoding="utf-8")  # uncommitted change
    script = Path(__file__).resolve().parents[1] / "scripts" / "competition_mvp" / "make_target.py"

    def run():
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(script),
                "--label",
                "T",
                "--repo",
                str(repo),
                "--python",
                sys.executable,
                "--config",
                "configs/a.yaml",
                "--out",
                str(tmp_path / "o.yaml"),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env={**__import__("os").environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    r = run()
    assert r.returncode != 0 and "커밋하지 않은 변경" in (r.stdout + r.stderr)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-qam",
            "c",
        ],
        check=True,
        capture_output=True,
    )
    (repo / "c.jsonl").write_text("{}\n", encoding="utf-8")
    (repo / "idx").mkdir()
    r = run()
    assert r.returncode != 0 and "index_meta.json" in (r.stdout + r.stderr)
