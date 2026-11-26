"""Small serial self-evaluation runner reusing Lab contracts, locks and diagnostics."""

from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from brag.schemas import PipelineResult, RunRecord

from ..self_eval_live.budget import BudgetBlocked, Ledger
from ..self_eval_live.transport import LocalTransport, VMTransport, file_sha, validate_target
from .competition_exam import read_json, verify_exam
from .competition_grade import score, summarize
from .corpus import digest
from .exam_freeze import write_new
from .execution_contracts import (
    PreflightEvidence,
    binding_fingerprint,
    preflight,
    validate_approval,
)
from .export import _cell
from .fingerprint import current_code
from .improvement import load_priority_policy, owner_handoffs, prioritize
from .paths import _no_links, validate_run_id
from .policy_registry import PolicyRegistry
from .storage import RunLock


def now():
    return datetime.now().astimezone().isoformat()


def competition_code_fingerprint():
    live = Path(__file__).parents[1] / "self_eval_live"
    return digest(
        {
            "offline_lab": current_code()["fingerprint"],
            "live_boundary": {p.name: file_sha(p) for p in sorted(live.glob("*.py"))},
        }
    )


def plan_execution(
    exam_path,
    bank_path,
    review_path,
    authority_path,
    target_paths,
    *,
    registry,
    policy_id,
    policy_version,
    observation_path,
    repeats,
    limits,
    out,
):
    exam, bank, review, authority = map(
        read_json, (exam_path, bank_path, review_path, authority_path)
    )
    verify_exam(exam, bank, review, authority)
    if type(repeats) is not int or repeats not in {1, 2} or not 1 <= len(target_paths) <= 2:
        raise ValueError("one_or_two_configurations_and_independent_rounds")
    import yaml

    targets = []
    for path in target_paths:
        path = Path(path)
        _no_links(path)
        if path.suffix.lower() not in {".yaml", ".yml"}:
            raise ValueError("target_yaml_required")
        targets.append(yaml.safe_load(path.read_text("utf-8")))
    for t in targets:
        validate_run_id(t["label"])
        if len(t["label"]) > 12:
            raise ValueError("configuration_label_too_long")
    if len({t["label"] for t in targets}) != len(targets):
        raise ValueError("duplicate_configuration_label")
    if exam["scope"] != "SYNTHETIC_FIXTURE":
        for t in targets:
            validate_target(t)
    elif any(t.get("kind") != "MOCK" for t in targets):
        raise ValueError("fixture_plan_cannot_target_real_transport")
    policy = PolicyRegistry(Path(registry)).read(policy_id, policy_version)
    c = dict(exam["corpus"])
    if exam["scope"] != "SYNTHETIC_FIXTURE":
        # Gold binds the source PDF corpus. Execution approval additionally binds
        # concrete chunking/index artifacts; never invent a hash for source-only drafts.
        execution = [
            {key: t[key] for key in ("chunks_sha256", "chunking_version", "index_version")}
            for t in targets
        ]
        if any(value != execution[0] for value in execution):
            raise ValueError("ab_corpus_chunk_index_must_match")
        c.update(execution[0])
    binding = {
        "binding_version": 1,
        "scope": exam["scope"],
        "purpose": "COMPETITION_SELF_EVALUATION",
        "exam_id": "self-" + exam["exam_fingerprint"][:16],
        "exam_sha256": exam["exam_fingerprint"],
        "gold_version": exam["gold_review_fingerprint"],
        "gold_sha256": digest([x["facts"] for x in exam["items"]]),
        "corpus_version": c["version"],
        "corpus_manifest_sha256": c["manifest_sha256"],
        "chunks_sha256": c["chunks_sha256"],
        "chunking_version": c["chunking_version"],
        "index_version": c["index_version"],
        "config_fingerprint": digest(targets),
        "policy_id": policy_id,
        "policy_version": policy_version,
        "policy_fingerprint": policy["policy_fingerprint"],
        "adapter": "competition-local-vm-1",
        "target_environment": digest(targets),
        "models": sorted({m for t in targets for m in t["models"]}),
        "question_count": len(exam["items"]),
        "repeats": repeats,
        "limits": limits,
    }
    subject = binding_fingerprint(binding)
    inputs = [exam_path, bank_path, review_path, authority_path, observation_path, *target_paths]
    files = {str(Path(p).absolute()): file_sha(p) for p in inputs}
    plan = {
        "schema": "competition-plan-1",
        "scope": exam["scope"],
        "binding": binding,
        "subject_fingerprint": subject,
        "exam": exam,
        "targets": targets,
        "input_files": files,
        "exam_path": str(exam_path),
        "bank_path": str(bank_path),
        "review_path": str(review_path),
        "authority_path": str(authority_path),
        "policy": policy,
        "registry": str(registry),
        "observation": read_json(observation_path),
        "code_fingerprint": competition_code_fingerprint(),
        "total_runs": len(exam["items"]) * len(targets) * repeats,
    }
    plan["fingerprint"] = digest(plan)
    write_new(Path(out), plan)
    return plan


def verify_plan(plan):
    if plan["schema"] != "competition-plan-1" or plan["fingerprint"] != digest(
        {k: v for k, v in plan.items() if k != "fingerprint"}
    ):
        raise ValueError("execution_plan_changed")
    if competition_code_fingerprint() != plan["code_fingerprint"]:
        raise ValueError("lab_execution_code_changed")
    for path, sha in plan["input_files"].items():
        _no_links(Path(path))
        if file_sha(path) != sha:
            raise ValueError("pinned_execution_input_changed")
    b, exam = plan["binding"], plan["exam"]
    if (
        b["config_fingerprint"] != digest(plan["targets"])
        or b["exam_sha256"] != exam["exam_fingerprint"]
        or b["gold_sha256"] != digest([x["facts"] for x in exam["items"]])
        or b["gold_version"] != exam["gold_review_fingerprint"]
        or b["question_count"] != len(exam["items"])
        or plan["scope"] != b["scope"]
        or plan["scope"] != exam["scope"]
        or plan["total_runs"] != len(exam["items"]) * len(plan["targets"]) * b["repeats"]
    ):
        raise ValueError("execution_subject_internal_mismatch")
    verify_exam(
        plan["exam"],
        read_json(plan["bank_path"]),
        read_json(plan["review_path"]),
        read_json(plan["authority_path"]),
    )
    live = PolicyRegistry(Path(plan["registry"])).read(
        plan["policy"]["policy_id"], plan["policy"]["policy_version"]
    )
    if (
        live != plan["policy"]
        or binding_fingerprint(plan["binding"]) != plan["subject_fingerprint"]
    ):
        raise ValueError("pinned_policy_or_binding_changed")
    return plan


def check_preflight(plan, approval, *, output=None, resume=False):
    verify_plan(plan)
    synthetic = plan["scope"] == "SYNTHETIC_FIXTURE"
    if not synthetic:
        for target in plan["targets"]:
            validate_target(target)
            for key in ("chunking_version", "index_version"):
                value = plan["binding"][key]
                if (
                    value.startswith(("UNVERIFIED", "REVIEW_REQUIRED", "PENDING"))
                    or target.get(key) != value
                ):
                    raise ValueError("target_chunk_or_index_version_unverified")
            if target["kind"] == "LOCAL":
                # Corpus file identities must be the approved execution corpus.
                for key, expected in (
                    ("corpus_manifest_path", plan["binding"]["corpus_manifest_sha256"]),
                    ("chunks_path", plan["binding"]["chunks_sha256"]),
                ):
                    if (
                        target["assets"].get(target[key]) != expected
                        or file_sha(target[key]) != expected
                    ):
                        raise ValueError("target_corpus_not_exam_corpus")
    credentials = synthetic or all(
        ("OPENAI_API_KEY" in os.environ)
        if t["kind"] == "LOCAL"
        else (t["auth_scheme"] == "none" or t["auth_env"] in os.environ)
        for t in plan["targets"]
    )
    evidence = PreflightEvidence(
        plan["subject_fingerprint"],
        synthetic,
        gold_approved=True,
        exam_frozen=True,
        corpus_integrity=True,
        target_config_confirmed=True,
        materials_authorized=True,
        hidden_materials_excluded=True,
        credentials_present=credentials,
        repeat_cache_compatible=True,
        output_writable=output is None or Path(output).parent.is_dir(),
        duplicate_execution_absent=output is None or not Path(output).exists() or resume,
        existing_runs_preserved=True,
    )
    report = preflight(
        plan["binding"], plan["policy"], plan["observation"], approval, evidence, now=now()
    )
    # Old generic preflight stays unchanged; this executor supplies the actual guarded transport.
    report["mvp_execution_eligible"] = report["contracts_ready"]
    report["execution_ready"] = False  # Preflight never executes a request.
    report["trace_required_for_answer_scoring"] = False
    return report


def _db(path):
    db = sqlite3.connect(path, timeout=10)
    db.execute("PRAGMA synchronous=FULL")
    db.execute(
        "CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY,status TEXT,payload TEXT,sha TEXT)"
    )
    return db


def _records(db):
    records = []
    for status, payload, sha in db.execute("SELECT status,payload,sha FROM results ORDER BY key"):
        if status == "DONE":
            obj = json.loads(payload)
            if digest(obj) != sha:
                raise ValueError("result_digest_changed")
            records.append(obj)
    return records


def execute(
    plan,
    approval_path,
    output,
    *,
    approve_paid=False,
    resume=False,
    clear_stop=False,
    transport_factory=None,
    stop_after=None,
    emit=print,
):
    plan = verify_plan(plan)
    approval = read_json(approval_path)
    synthetic = plan["scope"] == "SYNTHETIC_FIXTURE"
    if not synthetic and not approve_paid:
        raise ValueError("separate_explicit_paid_execution_approval_required")
    if synthetic != (approval["approval_context"] == "SYNTHETIC_FIXTURE"):
        raise ValueError("fixture_approval_not_actual_approval")
    out = Path(output)
    _no_links(out)
    report = check_preflight(plan, approval, output=out, resume=resume)
    if not report["mvp_execution_eligible"]:
        raise ValueError(
            "preflight_blocked:"
            + ",".join(x["check"] for x in report["checks"][:-1] if x["status"] != "PASS")
        )
    if not resume:
        out.mkdir(exist_ok=False)
        write_new(
            out / "run_contract.json",
            {"plan": plan["fingerprint"], "approval_sha256": file_sha(approval_path)},
        )
    elif read_json(out / "run_contract.json") != {
        "plan": plan["fingerprint"],
        "approval_sha256": file_sha(approval_path),
    }:
        raise ValueError("resume_plan_or_approval_changed")
    with RunLock(out / "run.lock"):
        db = _db(out / "results.sqlite")
        budget_contract = {
            "subject": plan["subject_fingerprint"],
            "plan": plan["fingerprint"],
            "approval_sha256": file_sha(approval_path),
            "limits": approval["limits"],
        }

        def approved():
            verify_plan(plan)
            if file_sha(approval_path) != budget_contract["approval_sha256"]:
                raise ValueError("approval_file_changed")
            validate_approval(read_json(approval_path), plan["binding"], now=now())
            if (out / "STOP").exists():
                raise BudgetBlocked("stop_requested")

        ledger = Ledger(out / "budget.sqlite", budget_contract, approved)
        try:
            if clear_stop and (out / "STOP").exists():
                (out / "STOP").rename(out / ("STOP.saved-" + str(time.time_ns())))
            if db.execute("SELECT 1 FROM results WHERE status='RUNNING'").fetchone():
                raise ValueError("interrupted_inflight_result_unknown_no_automatic_duplicate")
            if ledger.snapshot()["uncertain_requests"]:
                raise ValueError("uncertain_cost_requires_reconciliation")
            done = {x[0] for x in db.execute("SELECT key FROM results WHERE status='DONE'")}
            completed = 0
            for round_index in range(plan["binding"]["repeats"]):
                for target in plan["targets"]:
                    transport = (
                        transport_factory(target)
                        if transport_factory
                        else (
                            LocalTransport(target)
                            if target["kind"] == "LOCAL"
                            else VMTransport(target)
                        )
                    )
                    if synthetic != bool(transport.is_mock):
                        raise ValueError("mock_and_real_transport_scope_mismatch")
                    for row in plan["exam"]["items"]:
                        key = f"{round_index}:{target['label']}:{row['item']['qid']}"
                        if key in done:
                            continue
                        if stop_after is not None and completed >= stop_after:
                            return {
                                "state": "STOPPED",
                                "completed": len(done),
                                "budget": ledger.snapshot(),
                            }
                        approved()
                        db.execute("INSERT INTO results(key,status) VALUES (?,'RUNNING')", (key,))
                        db.commit()
                        emit(
                            json.dumps(
                                {
                                    "current": key,
                                    "done": len(done),
                                    "planned": plan["total_runs"],
                                    "budget": ledger.snapshot(),
                                },
                                ensure_ascii=False,
                            )
                        )
                        context = {
                            "ledger": str(out / "budget.sqlite"),
                            "budget_contract": budget_contract,
                            "approval_path": str(approval_path),
                            "approval_sha256": file_sha(approval_path),
                            "subject_fingerprint": plan["subject_fingerprint"],
                            "item_key": key,
                            "request_id": "self-mvp-" + digest((plan["fingerprint"], key))[:24],
                            "stop_file": str(out / "STOP"),
                            "approval_check": approved,
                        }
                        t0 = time.perf_counter()
                        fatal = False
                        try:
                            response = transport.answer(row["item"]["question"], context)
                            if type(response.get("abstained")) is not bool or not isinstance(
                                response.get("answer"), str
                            ):
                                raise ValueError("invalid_transport_response")
                            PipelineResult.model_validate(
                                {
                                    "answer": response["answer"],
                                    "status": response["status"],
                                    "llm_calls": response.get("llm_calls", []),
                                    "retrieval": response.get("retrieval", {}),
                                    "cache_hit": response.get("cache_hit"),
                                }
                            )
                            if any(
                                type(x.get("page")) is not int
                                or x["page"] < 1
                                or not isinstance(x.get("document_id"), str)
                                for x in response.get("evidence", [])
                            ):
                                raise ValueError("invalid_citation_document_page")
                            if response["status"] in {"answered", "insufficient_evidence"} and (
                                (response["status"] == "insufficient_evidence")
                                != response["abstained"]
                            ):
                                raise ValueError("response_refusal_status_mismatch")
                            if response.get("cache_hit") is True:
                                response["observed_status"] = response["status"]
                                response["status"] = "generation_error"
                                response["error_type"] = "CompletedAnswerCacheNotIndependent"
                                fatal = True
                            if response.get("usage_complete") is not True:
                                fatal = True
                        except (KeyboardInterrupt, SystemExit):
                            raise  # RUNNING remains durable and cannot be blindly retried.
                        except Exception as exc:
                            response = {
                                "answer": "",
                                "status": "timeout"
                                if isinstance(exc, TimeoutError)
                                else "generation_error",
                                "abstained": False,
                                "evidence": [],
                                "cache_hit": None,
                                "usage_complete": False,
                                "error_type": type(exc).__name__,
                                "llm_calls": [],
                                "trace": None,
                            }
                            fatal = True
                        record = {
                            "key": key,
                            "configuration": target["label"],
                            "round": round_index,
                            "qid": row["item"]["qid"],
                            "question": row["item"]["question"],
                            "item": row["item"],
                            "response": response,
                            "latency_ms": (time.perf_counter() - t0) * 1000,
                            "score": score(
                                row,
                                response,
                                run_id="mvp-" + plan["fingerprint"][:16],
                                round_index=round_index,
                                scope=plan["scope"],
                            ),
                        }
                        record["run_record"] = RunRecord(
                            answer=response["answer"],
                            status=response["status"],
                            llm_calls=response.get("llm_calls", []),
                            retrieval=response.get("retrieval", {}),
                            cache_hit=response.get("cache_hit"),
                            run_id="mvp-" + plan["fingerprint"][:16],
                            qid=row["item"]["qid"],
                            config_name=target["label"],
                            git_sha=target.get(
                                "code_sha", target.get("deployment_sha", "TEST:fixture")
                            ),
                            started_at=datetime.now().astimezone(),
                            latency_ms=record["latency_ms"],
                        ).model_dump(mode="json")
                        payload = json.dumps(record, ensure_ascii=False)
                        db.execute(
                            "UPDATE results SET status='DONE',payload=?,sha=? WHERE key=?",
                            (payload, digest(record), key),
                        )
                        db.commit()
                        done.add(key)
                        completed += 1
                        emit(
                            json.dumps(
                                {"completed": key, "done": len(done), "budget": ledger.snapshot()}
                            )
                        )
                        if (
                            fatal
                            or ledger.snapshot()["uncertain_requests"]
                            or ledger.snapshot()["halted"]
                        ):
                            return {
                                "state": "STOPPED_REVIEW_REQUIRED",
                                "completed": len(done),
                                "budget": ledger.snapshot(),
                            }
            return {"state": "COMPLETED", "completed": len(done), "budget": ledger.snapshot()}
        finally:
            ledger.close()
            db.close()


def budget_report(run):
    from decimal import Decimal

    db = sqlite3.connect((run / "budget.sqlite").resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT item,kind,model,status,llm,embedding,reserved,cost,usage FROM requests ORDER BY id"
        ).fetchall()
    finally:
        db.close()
    result = {
        "requests": len(rows),
        "llm_calls": sum(r[4] for r in rows),
        "embedding_calls": sum(r[5] for r in rows),
        "confirmed_cost_usd": str(
            sum((Decimal(r[7]) for r in rows if r[7] is not None), Decimal(0))
        ),
        "unconfirmed_reserved_usd": str(
            sum((Decimal(r[6]) for r in rows if r[3] != "SETTLED"), Decimal(0))
        ),
        "uncertain_requests": sum(r[3] != "SETTLED" for r in rows),
        "per_item": {},
    }
    for item in sorted({r[0] for r in rows}):
        group = [r for r in rows if r[0] == item]
        uncertain = any(r[3] != "SETTLED" for r in group)
        inputs = outputs = reasoning = cached = 0
        for r in group:
            if not r[8]:
                continue
            u = json.loads(r[8])
            detail = u.get("calls", [u])
            for value in detail:
                inputs += value.get("input_tokens", 0)
                outputs += value.get("output_tokens", 0)
                cached += value.get("cached_input_tokens", 0)
                reasoning += (
                    value.get("raw_usage", {}).get("completion_tokens_details") or {}
                ).get("reasoning_tokens", 0)
        result["per_item"][item] = {
            "input_tokens": None if uncertain else inputs,
            "output_tokens": None if uncertain else outputs,
            "reasoning_tokens": None if uncertain else reasoning,
            "cached_input_tokens": None if uncertain else cached,
            "confirmed_cost_usd": str(
                sum((Decimal(r[7]) for r in group if r[7] is not None), Decimal(0))
            ),
            "unconfirmed_reserved_usd": str(
                sum((Decimal(r[6]) for r in group if r[3] != "SETTLED"), Decimal(0))
            ),
        }
    return result


def export_results(plan, output, export_dir, *, priority_policy=None):
    verify_plan(plan)
    run = Path(output)
    if (
        read_json(run / "run_contract.json")["plan"] != plan["fingerprint"]
        or not (run / "results.sqlite").is_file()
    ):
        raise ValueError("report_run_contract_missing_or_mismatched")
    with RunLock(run / "run.lock"):
        db = _db(run / "results.sqlite")
        try:
            records = _records(db)
        finally:
            db.close()
    out = Path(export_dir)
    _no_links(out)
    out.mkdir(exist_ok=False)
    summary = summarize(records, plan["total_runs"])
    costs = budget_report(run)
    summary["budget"] = costs
    import math

    for key, group in summary["groups"].items():
        config, round_text = key.rsplit(":round", 1)
        selected = [
            x for x in records if x["configuration"] == config and x["round"] == int(round_text)
        ]
        latencies = sorted(x["latency_ms"] for x in selected)
        usage = [
            costs["per_item"].get(x["key"], {"input_tokens": 0, "output_tokens": 0})
            for x in selected
        ]
        known = all(u["input_tokens"] is not None and u["output_tokens"] is not None for u in usage)
        group.update(
            planned=len(plan["exam"]["items"]),
            input_tokens=sum(u["input_tokens"] for u in usage) if known else None,
            output_tokens=sum(u["output_tokens"] for u in usage) if known else None,
            mean_latency_ms=sum(latencies) / len(latencies),
            p95_latency_ms=latencies[math.ceil(0.95 * len(latencies)) - 1],
            max_latency_ms=latencies[-1],
            latency_scope="ISOLATED_TRANSPORT_INCLUDING_INITIALIZATION_NOT_OFFICIAL_P95",
        )
    summary["automatic_answer_score_is_proxy"] = True
    summary["sample_scope"] = (
        "SYNTHETIC_FIXTURE" if plan["scope"] == "SYNTHETIC_FIXTURE" else "APPROVED_SELF_ONLY"
    )
    summary["comparisons"] = []
    for qid in sorted({x["qid"] for x in records}):
        group = [x for x in records if x["qid"] == qid]
        summary["comparisons"].append(
            {
                "qid": qid,
                "results": [
                    {
                        "configuration": x["configuration"],
                        "round": x["round"],
                        "answer_proxy": x["score"]["answer_proxy"],
                        "strict_gold_evidence": x["score"]["strict_gold_evidence"],
                        "answer_sha256": digest(x["response"]["answer"]),
                        "citations": x["response"]["evidence"],
                    }
                    for x in group
                ],
                "semantic_consistency": "REVIEW_REQUIRED",
            }
        )
    write_new(out / "summary.json", summary)
    (out / "records.jsonl").write_bytes(
        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in records).encode()
    )
    text = io.StringIO(newline="")
    w = csv.writer(text)
    w.writerow(
        [
            "qid",
            "configuration",
            "round",
            "question",
            "answer",
            "answer_proxy",
            "strict_gold",
            "status",
            "latency_ms",
        ]
    )
    for x in records:
        w.writerow(
            [
                _cell(v)
                for v in [
                    x["qid"],
                    x["configuration"],
                    x["round"],
                    x["question"],
                    x["response"]["answer"],
                    x["score"]["answer_proxy"],
                    x["score"]["strict_gold_evidence"],
                    x["response"]["status"],
                    x["latency_ms"],
                ]
            ]
        )
    (out / "scores.csv").write_bytes(text.getvalue().encode("utf-8-sig"))
    if priority_policy:
        rows = []
        for x in records:
            rows.append(
                {
                    "run_id": x["score"]["diagnosis"]["run_id"] + "-" + x["configuration"],
                    "qid": x["qid"],
                    "round_index": x["round"],
                    "origin": "synthetic_fixture"
                    if plan["scope"] == "SYNTHETIC_FIXTURE"
                    else "approved_non_hidden",
                    "diagnosis": {
                        **x["score"]["diagnosis"],
                        "run_id": x["score"]["diagnosis"]["run_id"] + "-" + x["configuration"],
                    },
                    "metadata": {"models": x["item"]["target_models"]},
                    "answerable": x["item"]["answerable"],
                    "response_metadata": {"abstained": x["response"]["abstained"]},
                }
            )
        from .offline_trace import STAGES

        for row in rows:
            row["identity"] = {"config_fingerprint": plan["binding"]["config_fingerprint"]}
            row["coverage"] = {
                stage: {"status": "UNAVAILABLE", "rate": None, "facts": []} for stage in STAGES
            }
            row["retrieval"] = {
                unit: {"status": "UNAVAILABLE", "at_k": {}, "mrr": None}
                for unit in ("page", "chunk")
            }
            row["rerank"] = {
                unit: {"status": "UNAVAILABLE", "at_k": {}, "mrr": None}
                for unit in ("page", "chunk")
            }
            row["retrieval_to_context_retention"] = None
        priorities = prioritize(rows, load_priority_policy(Path(priority_policy)))
        write_new(out / "priorities.json", priorities)
        write_new(out / "owner_handoffs.json", owner_handoffs(priorities))
    write_new(
        out / "export_manifest.json",
        {
            "state": "complete",
            "files": {p.name: file_sha(p) for p in out.iterdir() if p.is_file()},
            "official_score": False,
        },
    )
    return summary
