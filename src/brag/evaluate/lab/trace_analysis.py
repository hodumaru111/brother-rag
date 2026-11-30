"""Lab-only retrieval diagnostics. Missing observations are never zero scores."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict

from .diagnostics import diagnose
from .offline_trace import COMPONENTS, STAGES, chunk_key, fact_result, page_key, to_diagnostic


def coverage(bundle, item, stage, *, references=None):
    gold = item["gold"]
    if not gold["verified"] or bundle.data["origin"] != "synthetic_fixture":
        return {"status": "GOLD_PENDING", "rate": None, "facts": []}
    if gold.get("answerable") is False:
        return {"status": "NOT_APPLICABLE", "rate": None, "facts": []}
    snapshot = (item.get("stages") or {}).get(stage)
    if snapshot is None:
        return {"status": "UNAVAILABLE", "rate": None, "facts": []}
    values = [
        (f["fact_id"], *fact_result(item, stage, f, references=references)) for f in gold["facts"]
    ]
    yes = sum(v is True for _, v, _ in values)
    no = sum(v is False for _, v, _ in values)
    unknown = len(values) - yes - no
    if unknown or not snapshot["complete"]:
        status = "UNDETERMINED"
    elif yes == len(values):
        status = "FULL"
    elif yes:
        status = "PARTIAL"
    else:
        status = "MISSING"
    reasons = {reason for _, _, reason in values}
    if "WRONG_MODEL" in reasons:
        status = "WRONG_MODEL"
    elif "CONDITION_MISSING" in reasons or "FOOTNOTE_MISSING" in reasons:
        status = "QUALIFIER_MISSING"
    return {
        "status": status,
        "rate": yes / len(values) if values and not unknown and snapshot["complete"] else None,
        "satisfied": yes,
        "missing": no,
        "unknown": unknown,
        "total": len(values),
        "facts": [{"fact_id": f, "supported": v, "reason": reason} for f, v, reason in values],
    }


def retrieval_metrics(bundle, item, stage, ks, unit="page"):
    cov = coverage(bundle, item, stage)
    empty = {
        "status": cov["status"],
        "unit": unit,
        "first_relevant_rank": None,
        "mrr": None,
        "at_k": {
            str(k): {
                "hit": None,
                "atomic_union_recall": None,
                "required_fact_coverage": None,
                "all_required_facts": None,
            }
            for k in ks
        },
    }
    if cov["status"] in {"UNAVAILABLE", "GOLD_PENDING", "NOT_APPLICABLE"}:
        return empty
    snapshot = item["stages"][stage]
    if not snapshot["complete"]:
        empty["status"] = "PARTIAL_SNAPSHOT"
        return empty
    chunks = item.get("chunks") or []
    ranked = sorted(
        (c for c in chunks if c.get(stage + "_rank") is not None), key=lambda c: c[stage + "_rank"]
    )
    if any(
        ref.startswith("chunk:") and not any(chunk_key(c["chunk_id"]) == ref for c in ranked)
        for ref in snapshot["references"]
    ):
        empty["status"] = "RANK_UNAVAILABLE"
        return empty
    if snapshot["references"] and not ranked:
        empty["status"] = "RANK_UNAVAILABLE"
        return empty
    # Distinct atomic gold refs include OR alternatives: descriptive union recall,
    # never substituted for the AND/OR fact satisfaction metric below.
    refs = {
        r
        for f in item["gold"]["facts"]
        for op in f["support_options"]
        for r in op
        if r.startswith(unit + ":")
    }
    if not refs:
        empty["status"] = "GOLD_ATOMIC_BINDING_UNAVAILABLE"
        return empty

    def anchor(c):
        return (
            page_key(c["document_id"], c["physical_page"])
            if unit == "page"
            else chunk_key(c["chunk_id"])
        )

    relevant = [c[stage + "_rank"] for c in ranked if anchor(c) in refs]
    first = min(relevant) if relevant else None
    result = {
        "status": "AVAILABLE",
        "unit": unit,
        "first_relevant_rank": first,
        "mrr": 1 / first if first else 0,
        "at_k": {},
    }
    for k in ks:
        top = [c for c in ranked if c[stage + "_rank"] <= k]
        present = {anchor(c) for c in top}
        expanded = set()
        for c in top:
            expanded.update(
                (chunk_key(c["chunk_id"]), page_key(c["document_id"], c["physical_page"]))
            )
        fact_cov = coverage(bundle, item, stage, references=expanded)
        result["at_k"][str(k)] = {
            "hit": int(bool(refs & present)),
            "atomic_union_recall": len(refs & present) / len(refs),
            "required_fact_coverage": fact_cov["rate"],
            "all_required_facts": (fact_cov["rate"] == 1) if fact_cov["rate"] is not None else None,
        }
    return result


def analyze_bundle(bundle, ks):
    if (
        not isinstance(ks, (tuple, list))
        or not ks
        or any(type(k) is not int or k < 1 for k in ks)
        or len(set(ks)) != len(ks)
    ):
        raise ValueError("invalid_configured_k")
    data = bundle.data
    rows = []
    for item in data["items"]:
        diagnosis = diagnose(to_diagnostic(bundle, item))
        cov = {s: coverage(bundle, item, s) for s in STAGES}
        initial = {
            u: retrieval_metrics(bundle, item, "retrieval", ks, u) for u in ("page", "chunk")
        }
        rerank = {u: retrieval_metrics(bundle, item, "rerank", ks, u) for u in ("page", "chunk")}
        shared = [f for f in item["gold"]["facts"] if fact_result(item, "retrieval", f)[0] is True]
        kept = [f for f in shared if fact_result(item, "context", f)[0] is True]
        unknown = any(fact_result(item, "context", f)[0] is None for f in shared)
        retention = (
            len(kept) / len(shared)
            if shared
            and not unknown
            and item["gold"]["verified"]
            and data["origin"] == "synthetic_fixture"
            else None
        )
        deltas = {}
        for unit in ("page", "chunk"):
            a, b = initial[unit], rerank[unit]
            deltas[unit] = {
                str(k): {
                    field: (b["at_k"][str(k)][field] - a["at_k"][str(k)][field])
                    if type(a["at_k"][str(k)][field]) in (int, float)
                    and type(b["at_k"][str(k)][field]) in (int, float)
                    else None
                    for field in ("hit", "atomic_union_recall", "required_fact_coverage")
                }
                for k in ks
            }
        response = item.get("response") or {}
        transitions = []
        for before, after in zip(STAGES[:-1], STAGES[1:], strict=True):
            for f in item["gold"]["facts"]:
                a, _ = fact_result(item, before, f)
                b, _ = fact_result(item, after, f)
                transitions.append(
                    {
                        "fact_id": f["fact_id"],
                        "from_stage": before,
                        "to_stage": after,
                        "status": "OBSERVED_SUPPORT_LOSS"
                        if a is True and b is False
                        else "PRESERVED"
                        if a is True and b is True
                        else "UNDETERMINED",
                        "root_cause": "NOT_INFERRED_FROM_STAGE_ABSENCE",
                    }
                )
        rows.append(
            {
                "transitions": transitions,
                "run_id": data["identity"]["run_id"],
                "qid": item["qid"],
                "round_index": item["round_index"],
                "origin": data["origin"],
                "metadata": item.get("metadata") or {},
                "answerable": item["gold"].get("answerable"),
                "identity": data["identity"],
                "coverage": cov,
                "retrieval": initial,
                "rerank": rerank,
                "metric_deltas": deltas,
                "retrieval_to_context_retention": retention,
                "diagnosis": asdict(diagnosis),
                "model_scope": {s: model_scope_metrics(item, s) for s in ("retrieval", "rerank")},
                "retention_fact_denominator": len(shared),
                "response_metadata": {
                    "citations": response.get("citations"),
                    "text_available": response.get("text") is not None,
                    "approved_ref": response.get("approved_ref"),
                    "abstained": response.get("abstained"),
                    "execution_status": response.get("execution_status", "unknown"),
                    "latency_ms": response.get("latency_ms"),
                    "usage": response.get("usage"),
                },
                "chunk_metadata": [
                    {
                        k: c.get(k)
                        for k in (
                            "chunk_id",
                            "document_id",
                            "physical_page",
                            "applicable_models",
                            "retrieval_rank",
                            "retrieval_score",
                            "rerank_rank",
                            "rerank_score",
                            "context_included",
                            "context_order",
                            "approved_text_ref",
                        )
                    }
                    for c in item.get("chunks") or []
                ],
            }
        )
    return rows


def summarize_rows(rows):
    keys = [(r["run_id"], r["round_index"], r["qid"]) for r in rows]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate_analysis_row")
    confirmed = 0
    causes = Counter()
    insufficient = 0
    analyzable = 0
    for row in rows:
        findings = row["diagnosis"]["findings"]
        errors = {
            f["category"]
            for f in findings
            if f["is_error"] and f["diagnostic_status"] == "CONFIRMED"
        }
        confirmed += bool(errors)
        causes.update(errors)
        observed = any(f["diagnostic_status"] == "CONFIRMED" for f in findings)
        observed |= any(row[s]["page"]["status"] == "AVAILABLE" for s in ("retrieval", "rerank"))
        analyzable += observed
        insufficient += row["diagnosis"]["review_required"] or any(
            row["coverage"][s]["rate"] is None and row["coverage"][s]["status"] != "NOT_APPLICABLE"
            for s in STAGES[:5]
        )
    return {
        "samples": len(rows),
        "analyzable_items": analyzable,
        "insufficient_evidence_items": insufficient,
        "confirmed_error_items": confirmed,
        "confirmed_error_rate": confirmed / analyzable if analyzable else None,
        "error_rate_denominator": "analyzable_items",
        "cause_counts": dict(causes),
    }


def aggregate_weakness(rows):
    axes = (
        "category",
        "domains",
        "difficulty",
        "models",
        "document_types",
        "answerable",
        "error_stage",
        "error_class",
        "profile",
        "configuration",
        "round",
    )
    output = {}
    for axis in axes:
        groups = defaultdict(list)
        for row in rows:
            meta = row["metadata"]
            findings = row["diagnosis"]["findings"]
            if axis == "configuration":
                values = [row["identity"].get("config_fingerprint")]
            elif axis == "round":
                values = [str(row["round_index"])]
            elif axis == "answerable":
                values = [str(row["answerable"])]
            elif axis == "error_stage":
                values = [f["affected_pipeline_stage"] for f in findings if f["is_error"]]
            elif axis == "error_class":
                values = [f["category"] for f in findings if f["is_error"]]
            else:
                value = meta.get(axis)
                values = value if isinstance(value, list) else [value]
            for v in sorted(set(values or ["UNAVAILABLE"]), key=str):
                groups[str(v) if v is not None else "UNAVAILABLE"].append(row)
        output[axis] = {label: summarize_rows(group) for label, group in groups.items()}
    return {
        "overall": summarize_rows(rows),
        "groups": output,
        "retrieval_metrics": aggregate_metrics(rows),
        "membership_rule": "문항은 각 버킷에서 1회, 복수 모델·영역·오류는 여러 버킷에 속함. 버킷 합은 전체 표본 수와 다를 수 있음.",
        "caution": "분석 가능과 일부 증빙 부족은 겹칠 수 있음. 표본만으로 일반화/개선효과/공식점수를 확정하지 않음.",
    }


def compare_bundles(left, right, axis, ks, round_left=None, round_right=None):
    if axis not in {"repeat", "chunking", "retrieval", "rerank", "generation"}:
        raise ValueError("comparison_axis")
    a, b = left.data, right.data
    ia, ib = a["identity"], b["identity"]
    reasons = []
    for key in ("corpus_version", "exam_sha256", "gold_sha256", "diagnostic_policy_version"):
        if ia.get(key) is None or ib.get(key) is None:
            reasons.append("UNAVAILABLE:" + key)
        elif ia[key] != ib[key]:
            reasons.append("MISMATCH:" + key)
    for key in COMPONENTS:
        va, vb = ia.get("components", {}).get(key), ib.get("components", {}).get(key)
        if va is None or vb is None:
            reasons.append("UNAVAILABLE_COMPONENT:" + key)
        elif va != vb and key != axis:
            reasons.append("UNCONTROLLED_COMPONENT:" + key)
    if axis != "chunking" and ia.get("index_version") != ib.get("index_version"):
        reasons.append("INDEX_CHANGED")
    if ia.get("index_version") is None or ib.get("index_version") is None:
        reasons.append("INDEX_UNAVAILABLE")
    if ia.get("config_fingerprint") is None or ib.get("config_fingerprint") is None:
        reasons.append("CONFIG_UNAVAILABLE")
    if axis == "repeat" and ia.get("config_fingerprint") != ib.get("config_fingerprint"):
        reasons.append("REPEAT_CONFIG_CHANGED")

    def select(bundle, selected):
        available = {i["round_index"] for i in bundle.data["items"]}
        if selected is None:
            if len(available) != 1:
                return None
            selected = next(iter(available))
        return [r for r in analyze_bundle(bundle, ks) if r["round_index"] == selected]

    ra, rb = select(left, round_left), select(right, round_right)
    if not ra or not rb:
        reasons.append("ROUND_SELECTION_REQUIRED_OR_EMPTY")
    if ra and rb and {r["qid"] for r in ra} != {r["qid"] for r in rb}:
        reasons.append("QUESTION_SET_MISMATCH")
    if a["origin"] != b["origin"]:
        reasons.append("ORIGIN_MISMATCH")
    if reasons:
        return {"status": "INCOMPATIBLE", "reasons": reasons, "paired_items": 0, "comparisons": []}
    lookup = {r["qid"]: r for r in rb}
    pairs = []
    for x in ra:
        y = lookup[x["qid"]]
        pairs.append(
            {
                "qid": x["qid"],
                "a_round": x["round_index"],
                "b_round": y["round_index"],
                "a_retrieval": x["retrieval"],
                "b_retrieval": y["retrieval"],
                "a_rerank": x["rerank"],
                "b_rerank": y["rerank"],
                "a_context": x["coverage"]["context"],
                "b_context": y["coverage"]["context"],
                "a_diagnosis": x["diagnosis"],
                "b_diagnosis": y["diagnosis"],
            }
        )
    return {
        "status": "COMPATIBLE_DECLARED_METADATA",
        "axis": axis,
        "paired_items": len(pairs),
        "comparisons": pairs,
        "reasons": [],
        "caution": "동일 선언메타데이터 비교이며 새 A/B 실행이나 실제 개선효과 확정이 아님. unavailable지표는 비교하지 않음.",
    }


def aggregate_metrics(rows):
    def average(values):
        valid = [v for v in values if v is not None]
        return {"value": sum(valid) / len(valid) if valid else None, "denominator": len(valid)}

    result = {}
    for stage in ("retrieval", "rerank"):
        result[stage] = {}
        for unit in ("page", "chunk"):
            metrics = [row[stage][unit] for row in rows]
            ks = sorted({k for m in metrics for k in m["at_k"]}, key=int)
            result[stage][unit] = {
                "states": dict(Counter(m["status"] for m in metrics)),
                "mrr": average([m["mrr"] for m in metrics]),
                "at_k": {
                    k: {
                        field: average([m["at_k"].get(k, {}).get(field) for m in metrics])
                        for field in (
                            "hit",
                            "atomic_union_recall",
                            "required_fact_coverage",
                            "all_required_facts",
                        )
                    }
                    for k in ks
                },
            }
    result["retrieval_to_context_retention"] = average(
        [r["retrieval_to_context_retention"] for r in rows]
    )
    return result


def model_scope_metrics(item, stage):
    if (item.get("stages") or {}).get(stage) is None:
        return {"candidate_tag_match_rate": None, "denominator": 0, "unavailable": True}
    models = set((item.get("metadata") or {}).get("models") or [])
    candidates = [c for c in item.get("chunks") or [] if c.get(stage + "_rank") is not None]
    values = [
        bool(models & set(c["applicable_models"]))
        for c in candidates
        if models and c.get("applicable_models") is not None
    ]
    return {
        "candidate_tag_match_rate": sum(values) / len(values) if values else None,
        "denominator": len(values),
        "candidate_count": len(candidates),
        "unavailable_candidates": len(candidates) - len(values),
        "basis": "metadata overlap only; not model-specific fact support",
    }


def analyze_mock_snapshot(snapshot, ks):
    """Legacy Mock grades have metadata, but no actual retrieval/context trace."""
    import json

    from .diagnostic_export import diagnose_mock_export

    if not ks or any(type(k) is not int or k < 1 for k in ks) or len(set(ks)) != len(ks):
        raise ValueError("invalid_configured_k")
    diagnoses = diagnose_mock_export(snapshot)
    exams = {(r["round"], r["qid"]): r for r in snapshot.jsonl("exam.jsonl")}
    man = json.loads(snapshot.files["run_manifest.json"])
    golds = {(g["round"], g["qid"]): g for g in snapshot.jsonl("gold.jsonl")}
    rows = []
    for d in diagnoses:
        e = exams[d.round_index, d.qid]
        answerable = golds[d.round_index, d.qid]["answerable"]

        def unavailable(unit, answerable=answerable):
            return {
                "status": "NOT_APPLICABLE" if answerable is False else "UNAVAILABLE",
                "unit": unit,
                "mrr": None,
                "first_relevant_rank": None,
                "at_k": {
                    str(k): {
                        "hit": None,
                        "atomic_union_recall": None,
                        "required_fact_coverage": None,
                        "all_required_facts": None,
                    }
                    for k in ks
                },
            }

        rows.append(
            {
                "run_id": d.run_id,
                "qid": d.qid,
                "round_index": d.round_index,
                "origin": "synthetic_fixture",
                "metadata": {
                    "category": e["category"],
                    "difficulty": e["difficulty"],
                    "domains": None,
                    "models": None,
                    "document_types": None,
                    "profile": None,
                },
                "answerable": answerable,
                "identity": {
                    "config_fingerprint": man.get("config_sha256"),
                    "corpus_version": None,
                    "index_version": None,
                    "exam_sha256": man.get("exam_sha256"),
                    "gold_sha256": man.get("gold_sha256"),
                },
                "coverage": {
                    s: {
                        "status": "NOT_APPLICABLE" if answerable is False else "UNAVAILABLE",
                        "rate": None,
                        "facts": [],
                    }
                    for s in STAGES
                },
                "retrieval": {u: unavailable(u) for u in ("page", "chunk")},
                "rerank": {u: unavailable(u) for u in ("page", "chunk")},
                "retrieval_to_context_retention": None,
                "diagnosis": asdict(d),
                "response_metadata": {
                    "text_available": None,
                    "approved_ref": "legacy-export",
                    "abstained": True
                    if d.answer_status == "refused"
                    else False
                    if d.answer_status == "answered"
                    else None,
                    "citations": None,
                    "execution_status": d.answer_status,
                    "latency_ms": None,
                    "usage": None,
                },
                "chunk_metadata": [],
                "transitions": [],
                "retention_fact_denominator": 0,
            }
        )
    return rows
