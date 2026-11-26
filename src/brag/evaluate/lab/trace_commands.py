"""Offline trace CLI. Read-only source runs, exclusive sidecar outputs."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import sqlite3
from pathlib import Path

from .config import find_repo_root
from .corpus import load_corpus
from .diagnostic_export import diagnose_mock_export, write_diagnostic_sidecar
from .export import ExportNotConsumable, VerifiedExport, _cell, _check_once
from .materials import load_import_policy
from .offline_trace import load_trace
from .paths import _no_links, run_dir_for
from .storage import Store
from .trace_analysis import aggregate_weakness, analyze_bundle, compare_bundles

TRACE_COMMANDS = ("trace-register", "trace-analyze", "trace-run", "trace-show", "trace-compare")


def register_trace_commands(sub):
    for name in TRACE_COMMANDS:
        p = sub.add_parser(name, help="오프라인 진단(실제 RAG/API 호출 없음)")
        if name == "trace-register":
            p.add_argument("--input", required=True)
            p.add_argument("--registry", required=True)
        elif name == "trace-analyze":
            p.add_argument("--registration", required=True)
        elif name == "trace-run":
            p.add_argument("--run-id", required=True)
        elif name == "trace-show":
            p.add_argument("--report", required=True)
        elif name == "trace-compare":
            p.add_argument("--left", required=True)
            p.add_argument("--right", required=True)
            p.add_argument(
                "--axis",
                choices=("repeat", "chunking", "retrieval", "rerank", "generation"),
                required=True,
            )
            p.add_argument("--round-a", type=int)
            p.add_argument("--round-b", type=int)
        if name in {"trace-register", "trace-analyze", "trace-compare"}:
            p.add_argument("--policy", required=True)
            p.add_argument("--corpus-manifest")
            p.add_argument("--corpus-sha")
        if name in {"trace-analyze", "trace-compare", "trace-run"}:
            p.add_argument("--k", required=True, help="명시적 진단 K CSV")
        if name in {"trace-analyze", "trace-run", "trace-compare"}:
            p.add_argument("--out", required=True)


def _local_cache(path, root):
    p = Path(path)
    if not p.is_absolute():
        raise ValueError("absolute_cache_path_required")
    _no_links(p)
    if not p.resolve().is_relative_to(root.resolve() / ".cache/evaluation-lab"):
        raise ValueError("trace_output_must_be_lab_cache")
    return p


def _corpus(args):
    if args.corpus_manifest or args.corpus_sha:
        if not args.corpus_manifest or not args.corpus_sha:
            raise ValueError("manifest_and_sha_required")
        manifest_path = Path(args.corpus_manifest)
        _no_links(manifest_path)
        if manifest_path.suffix.lower() != ".json":
            raise ValueError("corpus_manifest_json_required")
        return load_corpus(
            Path(args.corpus_manifest),
            trusted_manifest_sha256=args.corpus_sha,
            corpus_id="offline-trace-corpus",
        )
    return None


def register_trace(source, registry, policy, *, corpus=None):
    bundle = load_trace(source, policy, corpus=corpus)
    registry.mkdir(parents=True, exist_ok=True)
    _no_links(registry)
    record = {
        "format": "lab-trace-registration-1",
        "source_path": bundle.source_path,
        "source_sha256": bundle.source_sha256,
        "origin": bundle.data["origin"],
        "identity": bundle.data["identity"],
        "items": len(bundle.data["items"]),
        "state": "VALIDATED_NOT_GOLD_APPROVED",
    }
    path = registry / (bundle.source_sha256 + ".json")
    with path.open("x", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)
    return path


def read_registration(path, policy, *, corpus=None):
    _no_links(path)
    value = json.loads(path.read_text("utf-8"))
    if value.get("format") != "lab-trace-registration-1":
        raise ValueError("registration_format")
    bundle = load_trace(
        Path(value["source_path"]), policy, corpus=corpus, expected_sha256=value["source_sha256"]
    )
    if bundle.data["identity"] != value["identity"] or bundle.data["origin"] != value["origin"]:
        raise ValueError("registration_identity")
    return bundle


def read_mock_export_readonly(source):
    """Reuse export hash validation and Store read methods without Store.__init__."""
    _no_links(source)
    meta = json.loads((source / "run_manifest.json").read_text("utf-8"))
    if meta.get("mock") is not True or meta.get("adapter") != "mock":
        raise ValueError("only_declared_lab_mock_run_allowed")
    manifest, files = _check_once(source)
    for suffix in ("-wal", "-journal"):
        side = source / ("state.sqlite" + suffix)
        if side.exists() and side.stat().st_size:
            raise ValueError("active_or_uncheckpointed_db_not_read")
    db = source / "state.sqlite"
    _no_links(db)
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    try:
        view = object.__new__(Store)
        view.conn = con
        current = (
            view.results_digest() == manifest["db_snapshot"]["results_digest"]
            and view.get_meta("status") == manifest["db_snapshot"]["status"]
        )
    finally:
        con.close()
    if not current:
        raise ValueError("stale_export")
    return VerifiedExport(manifest, files, "current")


def export_analysis(rows, out, *, source_sha256, comparison=None):
    _no_links(out)
    out.mkdir(parents=True, exist_ok=False)
    _no_links(out)
    summary = aggregate_weakness(rows)
    files = {
        "analysis.jsonl": "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
        "summary.json": json.dumps(summary, ensure_ascii=False, indent=2),
    }
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(
        [
            "run_id",
            "round_index",
            "qid",
            "stage",
            "unit",
            "K",
            "status",
            "Hit",
            "AtomicUnionRecall",
            "FactCoverage",
            "MRR",
        ]
    )
    for row in rows:
        for stage in ("retrieval", "rerank"):
            for unit, metrics in row[stage].items():
                for k, v in metrics["at_k"].items():
                    w.writerow(
                        [
                            _cell(x)
                            for x in [
                                row["run_id"],
                                row["round_index"],
                                row["qid"],
                                stage,
                                unit,
                                k,
                                metrics["status"],
                                v["hit"],
                                v["atomic_union_recall"],
                                v["required_fact_coverage"],
                                metrics["mrr"],
                            ]
                        ]
                    )
    files["metrics.csv"] = buf.getvalue()
    files["report.md"] = (
        "# 오프라인 진단\n\n자체/합성 진단이며 공식 점수·실제 개선효과가 아니다.\n\n"
        + json.dumps(summary["overall"], ensure_ascii=False, indent=2)
    )
    if comparison is not None:
        files["comparison.json"] = json.dumps(comparison, ensure_ascii=False, indent=2)
    manifest = {
        "format": "lab-trace-analysis-1",
        "state": "in_progress",
        "source_sha256": source_sha256,
        "files": {},
    }
    (out / "analysis_manifest.json").write_text(json.dumps(manifest), "utf-8")
    for name, text in files.items():
        (out / name).write_text(text, "utf-8")
        manifest["files"][name] = hashlib.sha256((out / name).read_bytes()).hexdigest()
    manifest["state"] = "complete"
    (out / "analysis_manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
    return summary


def run_trace_command(args):
    try:
        root = find_repo_root()
        if args.cmd == "trace-run":
            out = _local_cache(args.out, root)
            source = run_dir_for(root, None, args.run_id)
            snapshot = read_mock_export_readonly(source)
            rows = diagnose_mock_export(snapshot)
            result = write_diagnostic_sidecar(snapshot, rows, out, source_dir=source)
            from .trace_analysis import analyze_mock_snapshot

            legacy_rows = analyze_mock_snapshot(
                snapshot, tuple(int(k.strip()) for k in args.k.split(","))
            )
            export_analysis(
                legacy_rows,
                out / "trace-summary",
                source_sha256=hashlib.sha256(
                    json.dumps(snapshot.manifest, sort_keys=True).encode()
                ).hexdigest(),
            )
        elif args.cmd == "trace-show":
            report = _local_cache(args.report, root)
            _manifest, _rows, result = read_analysis_report(report)
        else:
            policy = load_import_policy(Path(args.policy))
            corpus = _corpus(args)
            if args.cmd == "trace-register":
                path = register_trace(
                    Path(args.input), _local_cache(args.registry, root), policy, corpus=corpus
                )
                result = {"registration": str(path), "state": "VALIDATED_NOT_GOLD_APPROVED"}
            else:
                ks = tuple(int(v.strip()) for v in args.k.split(","))
                out = _local_cache(args.out, root)
                left = read_registration(
                    _local_cache(
                        args.left if args.cmd == "trace-compare" else args.registration, root
                    ),
                    policy,
                    corpus=corpus,
                )
                rows = analyze_bundle(left, ks)
                comparison = None
                if args.cmd == "trace-compare":
                    right = read_registration(_local_cache(args.right, root), policy, corpus=corpus)
                    comparison = compare_bundles(
                        left, right, args.axis, ks, args.round_a, args.round_b
                    )
                result = export_analysis(
                    rows, out, source_sha256=left.source_sha256, comparison=comparison
                )
                if comparison is not None:
                    result = {"comparison_status": comparison["status"], "output": str(out)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        sqlite3.Error,
        ExportNotConsumable,
    ) as exc:
        print("offline_trace_error:" + type(exc).__name__)
        return 2


def read_analysis_report(report):
    _no_links(report)
    manifest = json.loads((report / "analysis_manifest.json").read_text("utf-8"))
    if manifest.get("state") != "complete":
        raise ValueError("incomplete_analysis")
    allowed = {
        "analysis.jsonl",
        "summary.json",
        "metrics.csv",
        "report.md",
        "comparison.json",
    }
    if not set(manifest["files"]) <= allowed:
        raise ValueError("analysis_file_scope")
    blobs = {}
    for name, sha in manifest["files"].items():
        _no_links(report / name)
        blobs[name] = (report / name).read_bytes()
        if hashlib.sha256(blobs[name]).hexdigest() != sha:
            raise ValueError("analysis_modified")
    return (
        manifest,
        [json.loads(s) for s in blobs["analysis.jsonl"].decode("utf-8").splitlines() if s.strip()],
        json.loads(blobs["summary.json"]),
    )
