"""Offline trace contracts and metrics use synthetic, non-hidden fixtures only."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
from lab_helpers import no_network  # noqa: F401

from brag.evaluate.lab.materials import ImportPolicy
from brag.evaluate.lab.offline_trace import OfflineTrace, load_trace
from brag.evaluate.lab.trace_analysis import aggregate_weakness, analyze_bundle, compare_bundles
from brag.evaluate.lab.trace_commands import (
    export_analysis,
    read_mock_export_readonly,
    read_registration,
    register_trace,
)


def payload():
    models = ["DCP-T530DW"]
    chunks = [
        {
            "chunk_id": f"c{p}",
            "document_id": "D",
            "physical_page": p,
            "applicable_models": models,
            "chunk_text": "DO_NOT_LEAK_CHUNK_BODY",
            "approved_text_ref": None,
            "retrieval_rank": p,
            "retrieval_score": 0.1 * p,
            "rerank_rank": {1: 2, 2: 3, 3: 4, 4: 1}[p],
            "rerank_score": 100 - p,
            "context_included": True,
            "context_order": p,
        }
        for p in range(1, 5)
    ]
    refs = [f"chunk:c{p}" for p in range(1, 5)] + [f"page:D:{p}" for p in range(1, 5)]

    def proof(f, ops):
        return {
            "fact_id": f,
            "supported": True,
            "verified": True,
            "model_match": True,
            "conditions_complete": True,
            "footnotes_complete": True,
            "review_ref": "synthetic:proof",
            "supporting_options": ops,
        }

    proofs = [proof("f1", [["chunk:c1"]]), proof("f2", [["chunk:c2", "chunk:c3"], ["chunk:c4"]])]
    stages = {
        s: {"complete": True, "references": refs, "facts": copy.deepcopy(proofs)}
        for s in ("source", "chunk", "retrieval", "rerank", "context", "response", "citation")
    }
    stages["rerank"]["selected_references"] = refs
    identity = {
        "run_id": "synthetic-trace",
        "corpus_version": "corpus-v1",
        "index_version": "index-v1",
        "config_fingerprint": "c" * 64,
        "exam_sha256": "e" * 64,
        "gold_sha256": "f" * 64,
        "diagnostic_policy_version": "diagnostic-1",
        "components": {
            k: "fixture-" + k
            for k in (
                "chunking",
                "retrieval",
                "rerank",
                "generation",
                "embedding",
                "model",
                "reasoning",
                "runtime",
            )
        },
    }
    return {
        "format": "lab-offline-trace-1",
        "origin": "synthetic_fixture",
        "source_ref": "synthetic:trace",
        "identity": identity,
        "documents": [
            {"document_id": "D", "pages": 5, "models": models + ["DCP-T730DW"], "kind": "manual"}
        ],
        "items": [
            {
                "qid": "Q1",
                "round_index": 0,
                "binding": {"run_id": identity["run_id"], "qid": "Q1", "round_index": 0},
                "metadata": {
                    "category": "multi_evidence",
                    "difficulty": "상",
                    "domains": ["technical_specifications"],
                    "models": models,
                    "profile": "structure",
                    "document_types": ["manual"],
                },
                "gold": {
                    "verified": True,
                    "answerable": True,
                    "review_ref": "synthetic:gold",
                    "facts": [
                        {"fact_id": "f1", "support_options": [["page:D:1"]]},
                        {
                            "fact_id": "f2",
                            "support_options": [["page:D:2", "page:D:3"], ["page:D:4"]],
                            "requires_conditions": True,
                            "requires_footnotes": True,
                        },
                    ],
                },
                "chunks": chunks,
                "stages": stages,
                "response": {
                    "text": "DO_NOT_LEAK_RESPONSE_BODY",
                    "approved_ref": "synthetic:response",
                    "abstained": False,
                    "execution_status": "success",
                    "citations": ["page:D:1", "page:D:4"],
                    "latency_ms": 10.5,
                    "usage": {"input_tokens": 11, "output_tokens": 3, "total_tokens": 14},
                },
                "grade": {
                    "qid": "Q1",
                    "round_index": 0,
                    "outcome": "CORRECT",
                    "error_type": None,
                    "behavior": "answered",
                    "value_match": True,
                    "facts_covered": 2,
                    "facts_total": 2,
                    "evidence_ok": True,
                    "note": "synthetic",
                },
            }
        ],
    }


def policy(root):
    return ImportPolicy((root,), 1000000, 1000, 25)


def load(tmp_path, obj=None, name="trace.json"):
    path = tmp_path / name
    path.write_text(json.dumps(obj or payload()), "utf-8")
    return load_trace(path, policy(tmp_path))


def test_normal_metrics_and_or(tmp_path):
    b = load(tmp_path)
    r = analyze_bundle(b, (1, 2, 3, 4))[0]
    m = r["retrieval"]["page"]
    assert m["status"] == "AVAILABLE" and m["mrr"] == 1 and m["first_relevant_rank"] == 1
    assert m["at_k"]["1"]["hit"] == 1 and m["at_k"]["1"]["atomic_union_recall"] == 0.25
    assert m["at_k"]["2"]["required_fact_coverage"] == 0.5
    assert m["at_k"]["3"]["required_fact_coverage"] == 1
    assert r["rerank"]["page"]["at_k"]["2"]["required_fact_coverage"] == 1
    assert r["retrieval_to_context_retention"] == 1
    assert all(c["rate"] == 1 for c in r["coverage"].values())
    assert r["retrieval"]["chunk"]["status"] == "GOLD_ATOMIC_BINDING_UNAVAILABLE"


@pytest.mark.parametrize(
    "mutation",
    [
        "run",
        "qid",
        "round",
        "corpus",
        "index",
        "config",
        "grade",
        "duplicate_rank",
        "wrong_page",
        "wrong_doc",
        "chunk_conflict",
        "unknown_model",
        "duplicate_item",
        "bad_json",
        "missing_identity",
        "duplicate_json_key",
    ],
)
def test_integrity_failures(tmp_path, mutation):
    obj = payload()
    i = obj["items"][0]
    path = tmp_path / "bad.json"
    if mutation in {"run", "qid", "round"}:
        i["binding"][{"run": "run_id", "qid": "qid", "round": "round_index"}[mutation]] = (
            "different"
        )
    elif mutation in {"corpus", "index", "config"}:
        i["binding"][
            {"corpus": "corpus_version", "index": "index_version", "config": "config_fingerprint"}[
                mutation
            ]
        ] = "different"
    elif mutation == "grade":
        i["grade"]["qid"] = "other"
    elif mutation == "duplicate_rank":
        i["chunks"][1]["retrieval_rank"] = 1
    elif mutation == "wrong_page":
        i["chunks"][0]["physical_page"] = 99
    elif mutation == "wrong_doc":
        i["chunks"][0]["document_id"] = "MISSING"
    elif mutation == "unknown_model":
        i["chunks"][0]["applicable_models"] = ["BAD-MODEL"]
    elif mutation == "duplicate_item":
        obj["items"] *= 2
    elif mutation == "chunk_conflict":
        other = copy.deepcopy(i)
        other["qid"] = "Q2"
        other["binding"]["qid"] = "Q2"
        other["grade"]["qid"] = "Q2"
        other["chunks"][0]["chunk_text"] = "different"
        obj["items"].append(other)
    elif mutation == "missing_identity":
        del obj["identity"]
    path.write_text("{broken" if mutation == "bad_json" else json.dumps(obj), "utf-8")
    if mutation == "duplicate_json_key":
        path.write_text('{"format":1,"format":2}', "utf-8")
    with pytest.raises(ValueError):
        load_trace(path, policy(tmp_path))


def test_jsonl_and_changed_source(tmp_path):
    obj = payload()
    header = {k: v for k, v in obj.items() if k != "items"}
    text = (
        json.dumps({"record_type": "header", **header})
        + "\n"
        + json.dumps({"record_type": "item", **obj["items"][0]})
        + "\n"
    )
    p = tmp_path / "trace.jsonl"
    p.write_text(text, "utf-8")
    b = load_trace(p, policy(tmp_path))
    p.write_text(text + "{partial", "utf-8")
    with pytest.raises(ValueError):
        load_trace(p, policy(tmp_path))
    with pytest.raises(ValueError, match="changed"):
        load_trace(p, policy(tmp_path), expected_sha256=b.source_sha256)


def test_register_no_duplicate_or_source_copy(tmp_path):
    b = load(tmp_path)
    path = Path(b.source_path)
    original = path.read_bytes()
    reg = register_trace(path, tmp_path / "registry", policy(tmp_path))
    assert read_registration(reg, policy(tmp_path)).source_sha256 == b.source_sha256
    assert path.read_bytes() == original and "DO_NOT_LEAK" not in reg.read_text("utf-8")
    with pytest.raises(FileExistsError):
        register_trace(path, tmp_path / "registry", policy(tmp_path))


def test_missing_is_not_failed_retrieval(tmp_path):
    obj = payload()
    obj["items"][0]["stages"]["retrieval"] = None
    r = analyze_bundle(load(tmp_path, obj), (1,))[0]
    assert r["retrieval"]["page"]["at_k"]["1"]["hit"] is None
    assert r["coverage"]["retrieval"]["status"] == "UNAVAILABLE"
    assert "RETRIEVAL_MISS" not in r["diagnosis"]["error_categories"]


def test_explicit_failed_retrieval(tmp_path):
    obj = payload()
    s = obj["items"][0]["stages"]["retrieval"]
    s["references"] = []
    for c in obj["items"][0]["chunks"]:
        c["retrieval_rank"] = None
    for p in s["facts"]:
        p.update(supported=False, supporting_options=[])
    r = analyze_bundle(load(tmp_path, obj), (1,))[0]
    assert r["retrieval"]["page"]["at_k"]["1"]["hit"] == 0 and r["retrieval"]["page"]["mrr"] == 0
    assert "RETRIEVAL_MISS" in r["diagnosis"]["error_categories"]


@pytest.mark.parametrize("stage,cause", [("rerank", "RANKING_LOSS"), ("context", "CONTEXT_LOSS")])
def test_downstream_losses(tmp_path, stage, cause):
    obj = payload()
    s = obj["items"][0]["stages"][stage]
    for p in s["facts"]:
        p.update(supported=False, supporting_options=[])
    r = analyze_bundle(load(tmp_path, obj), (1,))[0]
    assert cause in r["diagnosis"]["error_categories"]


@pytest.mark.parametrize(
    "flag,status",
    [
        ("model_match", "WRONG_MODEL"),
        ("conditions_complete", "QUALIFIER_MISSING"),
        ("footnotes_complete", "QUALIFIER_MISSING"),
    ],
)
def test_flags_not_keyword_or_page_match(tmp_path, flag, status):
    obj = payload()
    s = obj["items"][0]["stages"]["retrieval"]
    s["facts"][1][flag] = False
    r = analyze_bundle(load(tmp_path, obj), (4,))[0]
    assert r["retrieval"]["page"]["at_k"]["4"]["hit"] == 1
    assert r["coverage"]["retrieval"]["status"] == status
    assert r["coverage"]["retrieval"]["rate"] == 0.5


def test_unreviewed_fact_not_verified_by_keywords(tmp_path):
    obj = payload()
    obj["items"][0]["stages"]["retrieval"]["facts"] = []
    r = analyze_bundle(load(tmp_path, obj), (4,))[0]
    assert r["retrieval"]["page"]["at_k"]["4"]["atomic_union_recall"] == 1
    assert r["retrieval"]["page"]["at_k"]["4"]["required_fact_coverage"] is None


def test_unanswerable_excluded_not_zero(tmp_path):
    obj = payload()
    i = obj["items"][0]
    i["gold"].update(answerable=False, facts=[])
    for s in i["stages"].values():
        s["facts"] = []
    i["response"].update(abstained=True, citations=None)
    i["grade"].update(behavior="refused", facts_covered=0, facts_total=0, evidence_ok=None)
    r = analyze_bundle(load(tmp_path, obj), (1,))[0]
    assert r["retrieval"]["page"]["status"] == "NOT_APPLICABLE"
    assert r["retrieval"]["page"]["mrr"] is None
    assert not r["diagnosis"]["error_categories"]


def test_pending_gold(tmp_path):
    obj = payload()
    obj["items"][0]["gold"]["verified"] = False
    r = analyze_bundle(load(tmp_path, obj), (1,))[0]
    assert r["retrieval"]["page"]["status"] == "GOLD_PENDING"
    assert r["diagnosis"]["review_required"]


def test_partial_snapshot_and_missing_rank(tmp_path):
    obj = payload()
    obj["items"][0]["stages"]["retrieval"]["complete"] = False
    assert (
        analyze_bundle(load(tmp_path, obj), (1,))[0]["retrieval"]["page"]["status"]
        == "PARTIAL_SNAPSHOT"
    )
    obj["items"][0]["stages"]["retrieval"]["complete"] = True
    for c in obj["items"][0]["chunks"]:
        c["retrieval_rank"] = None
    assert (
        analyze_bundle(load(tmp_path, obj, name="no-rank.json"), (1,))[0]["retrieval"]["page"][
            "status"
        ]
        == "RANK_UNAVAILABLE"
    )


def test_weakness_multimodel_no_double_count(tmp_path):
    obj = payload()
    obj["items"][0]["metadata"]["models"].append("DCP-T730DW")
    b = load(tmp_path, obj)
    rows = analyze_bundle(b, (1,))
    result = aggregate_weakness(rows)
    assert result["overall"]["samples"] == 1 and len(result["groups"]["models"]) == 2
    assert all(v["samples"] == 1 for v in result["groups"]["models"].values())
    with pytest.raises(ValueError):
        aggregate_weakness(rows + rows)


@pytest.mark.parametrize("axis", ["repeat", "chunking", "retrieval", "rerank", "generation"])
def test_compatible_comparisons(tmp_path, axis):
    left = payload()
    right = copy.deepcopy(left)
    right["identity"]["run_id"] = "comparison-b"
    right["items"][0]["binding"]["run_id"] = "comparison-b"
    if axis != "repeat":
        right["identity"]["components"][axis] = "changed"
        right["identity"]["config_fingerprint"] = "d" * 64
    a = load(tmp_path, left, "a.json")
    b = load(tmp_path, right, "b.json")
    result = compare_bundles(a, b, axis, (1,))
    assert result["status"] == "COMPATIBLE_DECLARED_METADATA" and result["paired_items"] == 1


@pytest.mark.parametrize(
    "field", ["exam_sha256", "gold_sha256", "corpus_version", "index_version", "config_fingerprint"]
)
def test_incompatible_comparisons(tmp_path, field):
    left = load(tmp_path)
    obj = payload()
    obj["identity"][field] = "b" * 64 if "sha256" in field or "fingerprint" in field else "other"
    result = compare_bundles(left, load(tmp_path, obj, "right.json"), "repeat", (1,))
    assert result["status"] == "INCOMPATIBLE" and not result["comparisons"]


def test_comparison_unavailable_not_equal(tmp_path):
    obj = payload()
    obj["identity"]["components"]["model"] = None
    a = load(tmp_path, obj)
    assert compare_bundles(a, a, "repeat", (1,))["status"] == "INCOMPATIBLE"


def test_actual_trace_requires_corpus_and_never_approves_gold(tmp_path):
    obj = payload()
    obj["origin"] = "approved_non_hidden"
    with pytest.raises(ValueError, match="corpus"):
        load(tmp_path, obj)
    # The normalized analysis bridge independently refuses to promote actual Gold flags.
    b = OfflineTrace(json.dumps(obj), "a" * 64, "synthetic-contract-test")
    assert analyze_bundle(b, (1,))[0]["retrieval"]["page"]["status"] == "GOLD_PENDING"


def test_hidden_origin_and_no_secret_upload(tmp_path):
    obj = payload()
    obj["origin"] = "official_hidden"
    with pytest.raises(ValueError):
        load(tmp_path, obj)
    p = tmp_path / "bad.json"
    p.write_text('{"OPENAI_API_KEY":"not-a-key"}', "utf-8")
    with pytest.raises(ValueError):
        load_trace(p, policy(tmp_path))


def test_export_body_redaction(tmp_path):
    b = load(tmp_path)
    rows = analyze_bundle(b, (1, 3))
    out = tmp_path / "out"
    export_analysis(rows, out, source_sha256=b.source_sha256)
    assert all("DO_NOT_LEAK" not in p.read_text("utf-8") for p in out.iterdir())
    manifest = json.loads((out / "analysis_manifest.json").read_text("utf-8"))
    assert manifest["state"] == "complete"
    for name, sha in manifest["files"].items():
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == sha
    with pytest.raises(FileExistsError):
        export_analysis(rows, out, source_sha256=b.source_sha256)


@pytest.mark.parametrize("ks", [(0,), (-1,), (True,), (1, 1), ()])
def test_invalid_k(tmp_path, ks):
    with pytest.raises(ValueError):
        analyze_bundle(load(tmp_path), ks)


def test_existing_mock_export_readonly(tmp_path, monkeypatch):
    from brag.evaluate.lab.config import LabConfig
    from brag.evaluate.lab.diagnostic_export import diagnose_mock_export
    from brag.evaluate.lab.engine import start_run
    from brag.evaluate.lab.storage import Store

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    res = start_run(LabConfig("readonly-offline"), repo_root=root, emit=lambda _: None)

    def hashes():
        return {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest()
            for p in res.out_dir.iterdir()
            if p.is_file()
        }

    before = hashes()

    def forbidden(*a, **kw):
        raise AssertionError("Store constructor must not run")

    monkeypatch.setattr(Store, "__init__", forbidden)
    snapshot = read_mock_export_readonly(res.out_dir)
    assert len(diagnose_mock_export(snapshot)) == 30
    assert hashes() == before


def test_cli_trace_flow(tmp_path, monkeypatch, capsys):
    from brag.evaluate.lab.cli import main

    root = tmp_path / "repo"
    root.mkdir()
    (root / ".git").mkdir()
    monkeypatch.chdir(root)
    cache = root / ".cache/evaluation-lab"
    cache.mkdir(parents=True)
    source = cache / "fixture.json"
    source.write_text(json.dumps(payload()), "utf-8")
    pol = cache / "policy.yaml"
    pol.write_text(
        json.dumps(
            {
                "allowed_roots": [str(cache)],
                "max_bytes": 1000000,
                "preview_chars": 1000,
                "max_pdf_pages": 25,
            }
        ),
        "utf-8",
    )
    reg = cache / "registry"
    out = cache / "analysis"
    assert (
        main(
            ["trace-register", "--input", str(source), "--registry", str(reg), "--policy", str(pol)]
        )
        == 0
    )
    registration = next(reg.glob("*.json"))
    assert (
        main(
            [
                "trace-analyze",
                "--registration",
                str(registration),
                "--out",
                str(out),
                "--policy",
                str(pol),
                "--k",
                "1,3",
            ]
        )
        == 0
    )
    assert main(["trace-show", "--report", str(out)]) == 0
    comparison = cache / "comparison"
    assert (
        main(
            [
                "trace-compare",
                "--left",
                str(registration),
                "--right",
                str(registration),
                "--axis",
                "repeat",
                "--out",
                str(comparison),
                "--policy",
                str(pol),
                "--k",
                "1",
            ]
        )
        == 0
    )
    assert "DO_NOT_LEAK" not in capsys.readouterr().out


def test_source_to_chunk_loss_not_guessed_boundary(tmp_path):
    obj = payload()
    for p in obj["items"][0]["stages"]["chunk"]["facts"]:
        p.update(supported=False, supporting_options=[])
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    assert any(
        t["from_stage"] == "source"
        and t["to_stage"] == "chunk"
        and t["status"] == "OBSERVED_SUPPORT_LOSS"
        for t in row["transitions"]
    )
    assert "CHUNK_BOUNDARY_LOSS" not in row["diagnosis"]["error_categories"]


def test_generation_fact_mismatch_with_context(tmp_path):
    obj = payload()
    for p in obj["items"][0]["stages"]["response"]["facts"]:
        p.update(supported=False, supporting_options=[])
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    findings = {f["category"]: f for f in row["diagnosis"]["findings"]}
    assert findings["INTERPRETATION_ERROR"]["diagnostic_status"] == "CONFIRMED"


def test_chunk_model_metadata_conflict_is_unknown_not_match(tmp_path):
    obj = payload()
    for c in obj["items"][0]["chunks"]:
        c["applicable_models"] = ["DCP-T730DW"]
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    assert row["coverage"]["retrieval"]["rate"] is None
    assert row["retrieval"]["page"]["at_k"]["4"]["hit"] == 1


def test_aggregate_denominators_do_not_zero_fill_missing(tmp_path):
    good = analyze_bundle(load(tmp_path), (4,))
    obj = payload()
    obj["items"][0]["qid"] = "Q2"
    obj["items"][0]["binding"]["qid"] = "Q2"
    obj["items"][0]["grade"]["qid"] = "Q2"
    obj["items"][0]["stages"]["retrieval"] = None
    missing = analyze_bundle(load(tmp_path, obj, "missing.json"), (4,))
    result = aggregate_weakness(good + missing)
    metrics = result["retrieval_metrics"]["retrieval"]["page"]
    assert metrics["at_k"]["4"]["hit"] == {"value": 1, "denominator": 1}
    assert result["overall"]["samples"] == 2


def test_compare_round_selection(tmp_path):
    obj = payload()
    second = copy.deepcopy(obj["items"][0])
    second["round_index"] = 1
    second["binding"]["round_index"] = 1
    second["grade"]["round_index"] = 1
    obj["items"].append(second)
    bundle = load(tmp_path, obj)
    assert compare_bundles(bundle, bundle, "repeat", (1,))["status"] == "INCOMPATIBLE"
    assert compare_bundles(bundle, bundle, "repeat", (1,), 0, 1)["paired_items"] == 1


def test_missing_response_flags_still_allow_retrieval_metrics(tmp_path):
    obj = payload()
    obj["items"][0]["response"]["abstained"] = None
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    assert row["retrieval"]["page"]["at_k"]["4"]["hit"] == 1
    assert row["diagnosis"]["answer_status"] == "unknown"


def test_rank_reference_inconsistency(tmp_path):
    obj = payload()
    obj["items"][0]["stages"]["retrieval"]["references"].remove("chunk:c1")
    obj["items"][0]["stages"]["retrieval"]["facts"][0]["supporting_options"] = [["page:D:1"]]
    with pytest.raises(ValueError):
        load(tmp_path, obj)


def test_mrr_uses_actual_rank_not_filtered_position(tmp_path):
    obj = payload()
    i = obj["items"][0]
    i["chunks"][0]["retrieval_rank"] = 5
    row = analyze_bundle(load(tmp_path, obj), (1, 2))[0]
    assert row["retrieval"]["page"]["first_relevant_rank"] == 2
    assert row["retrieval"]["page"]["mrr"] == 0.5
    assert row["retrieval"]["page"]["at_k"]["1"]["hit"] == 0


def test_candidate_model_scope_rate_is_metadata_only(tmp_path):
    obj = payload()
    obj["items"][0]["chunks"][0]["applicable_models"] = ["DCP-T730DW"]
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    assert row["model_scope"]["retrieval"]["candidate_tag_match_rate"] == 0.75
    assert row["model_scope"]["retrieval"]["denominator"] == 4


def test_citation_fact_support_and_generation_models(tmp_path):
    obj = payload()
    i = obj["items"][0]
    i["stages"]["citation"]["facts"][0].update(supported=False, supporting_options=[])
    i["checks"] = [
        {
            "cause": "GENERATION_MODEL_CONFUSION",
            "verdict": "FAIL",
            "review_ref": "synthetic:compare",
        }
    ]
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    found = {f["category"]: f["diagnostic_status"] for f in row["diagnosis"]["findings"]}
    assert found["CITATION_MISMATCH"] == "CONFIRMED"
    assert found["GENERATION_MODEL_CONFUSION"] == "CONFIRMED"


def test_rerank_loss_has_rerank_stage(tmp_path):
    obj = payload()
    for p in obj["items"][0]["stages"]["rerank"]["facts"]:
        p.update(supported=False, supporting_options=[])
    row = analyze_bundle(load(tmp_path, obj), (4,))[0]
    found = next(f for f in row["diagnosis"]["findings"] if f["category"] == "RANKING_LOSS")
    assert found["affected_pipeline_stage"] == "rerank"


def test_legacy_mock_summary_keeps_metadata_without_inventing_trace(tmp_path):
    from brag.evaluate.lab.config import LabConfig
    from brag.evaluate.lab.engine import start_run
    from brag.evaluate.lab.trace_analysis import analyze_mock_snapshot

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    result = start_run(LabConfig("legacy-summary"), repo_root=root, emit=lambda _: None)
    snapshot = read_mock_export_readonly(result.out_dir)
    rows = analyze_mock_snapshot(snapshot, (1, 3))
    assert len(rows) == 30 and all(r["metadata"]["category"] for r in rows)
    assert all(r["retrieval"]["page"]["at_k"]["1"]["hit"] is None for r in rows)
    assert any(r["answerable"] is False for r in rows)
    report = aggregate_weakness(rows)
    assert report["retrieval_metrics"]["retrieval"]["page"]["mrr"]["denominator"] == 0


def test_cli_existing_run_does_not_modify_source(tmp_path, monkeypatch):
    from brag.evaluate.lab.cli import main
    from brag.evaluate.lab.config import LabConfig
    from brag.evaluate.lab.engine import start_run

    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    monkeypatch.chdir(root)
    result = start_run(LabConfig("existing-cli"), repo_root=root, emit=lambda _: None)
    before = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in result.out_dir.iterdir()
        if p.is_file()
    }
    dest = root / ".cache/evaluation-lab/new-diagnostic"
    assert main(["trace-run", "--run-id", "existing-cli", "--out", str(dest), "--k", "1,3"]) == 0
    assert (dest / "trace-summary/summary.json").is_file()
    assert before == {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in result.out_dir.iterdir()
        if p.is_file()
    }
