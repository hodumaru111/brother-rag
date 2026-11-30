"""Approved self exam preparation; existing source attestations are never approvals."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from brag.schemas import EvalItem

from .allocation import joint_capacity
from .contracts import CATEGORIES, Difficulty
from .corpus import digest, require_hash
from .exam import question_hash
from .exam_freeze import write_new
from .exam_profiles import load_profile_registry
from .materials import _secret
from .paths import _no_links
from .policy_registry import exact, timestamp


def read_json(path):
    path = Path(path)
    _no_links(path)
    if path.suffix.lower() != ".json":
        raise ValueError("explicit_json_input_required")
    raw = path.read_bytes()

    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate_json_key")
            result[k] = v
        return result

    obj = json.loads(
        raw,
        object_pairs_hook=unique,
        parse_constant=lambda v: (_ for _ in ()).throw(ValueError("nonfinite_json")),
    )
    return obj


def validate_bank(bank):
    exact(bank, {"schema", "scope", "corpus", "items"})
    if bank["schema"] != "competition-bank-1" or bank["scope"] not in {
        "SELF_EVALUATION",
        "SYNTHETIC_FIXTURE",
    }:
        raise ValueError("forbidden_or_hidden_bank")
    exact(
        bank["corpus"],
        {"version", "manifest_sha256", "chunks_sha256", "chunking_version", "index_version"},
    )
    require_hash(bank["corpus"]["manifest_sha256"])
    if bank["corpus"]["chunks_sha256"] is not None:
        require_hash(bank["corpus"]["chunks_sha256"])
    if not isinstance(bank["items"], list) or not bank["items"]:
        raise ValueError("empty_bank")
    ids, questions = set(), set()
    for row in bank["items"]:
        exact(row, {"item", "difficulty", "lab_category", "facts", "source_id", "source_review"})
        item = EvalItem.model_validate(row["item"])
        if item.qid in ids or question_hash(item.question) in questions:
            raise ValueError("duplicate_bank_question")
        ids.add(item.qid)
        questions.add(question_hash(item.question))
        if _secret(json.dumps(row)):
            raise ValueError("credential_in_bank")
        if (
            row["difficulty"] not in {"상", "중", "하", "미지정"}
            or row["lab_category"] not in CATEGORIES
        ):
            raise ValueError("invalid_bank_profile")
        if row["source_review"] not in {"SOURCE_VERIFIED", "REVIEW_REQUIRED"}:
            raise ValueError("invalid_source_review")
        if not row["source_id"]:
            raise ValueError("source_id_required")
        if item.answerable:
            if len(row["facts"]) != len(item.key_facts):
                raise ValueError("fact_mapping_required")
            for text, fact in zip(item.key_facts, row["facts"], strict=True):
                exact(fact, {"fact_id", "text", "support_options"})
                if fact["text"] != text or not fact["fact_id"] or not fact["support_options"]:
                    raise ValueError("invalid_fact_evidence")
                for option in fact["support_options"]:
                    if not option or any(not isinstance(x, str) or "#p" not in x for x in option):
                        raise ValueError("fact_and_or_page_contract")
        elif row["facts"]:
            raise ValueError("refusal_facts_must_be_empty")
    return bank


def verify_gold_review(bank, review, authority):
    validate_bank(bank)
    exact(authority, {"scope", "authorized_reviewers", "required_roles"})
    exact(
        review,
        {
            "scope",
            "bank_fingerprint",
            "reviews",
            "materials_authorized",
            "hidden_materials_excluded",
        },
    )
    if (
        review["materials_authorized"] is not True
        or review["hidden_materials_excluded"] is not True
    ):
        raise ValueError("authorized_non_hidden_material_review_required")
    if review["scope"] != bank["scope"] or authority["scope"] != bank["scope"]:
        raise ValueError("fixture_and_team_approval_mismatch")
    if review["bank_fingerprint"] != digest(bank) or not review["reviews"]:
        raise ValueError("reviewed_bank_changed_or_unapproved")
    roles = set()
    for event in review["reviews"]:
        exact(event, {"reviewer", "role", "approved_at", "decision"})
        if (
            authority["authorized_reviewers"].get(event["reviewer"]) != event["role"]
            or event["decision"] != "APPROVED"
        ):
            raise ValueError("gold_reviewer_not_authorized")
        from datetime import datetime

        if timestamp(event["approved_at"]) > datetime.now().astimezone():
            raise ValueError("future_gold_approval")
        if event["role"] not in {"A", "B", "C"}:
            raise ValueError("unknown_team_review_role")
        if bank["scope"] == "SELF_EVALUATION" and event["reviewer"].startswith("TEST:"):
            raise ValueError("synthetic_reviewer_not_real_authority")
        roles.add(event["role"])
    if not set(authority["required_roles"]) or not set(authority["required_roles"]) <= roles:
        raise ValueError("required_team_gold_reviews_missing")
    if bank["scope"] == "SELF_EVALUATION":
        for row in bank["items"]:
            author = row["item"].get("author")
            if not author or not any(e["reviewer"] != author for e in review["reviews"]):
                raise ValueError("independent_gold_review_not_verified")
    if any(row["source_review"] != "SOURCE_VERIFIED" for row in bank["items"]):
        raise ValueError("source_review_incomplete")
    return digest(review)


def choose(
    bank,
    count,
    *,
    profiles=None,
    profile="balanced",
    difficulty="혼합",
    smoke=False,
    full_bank=False,
    qids=None,
):
    validate_bank(bank)
    if qids:  # explicit approved subset (e.g. chosen by filters/seed in the UI); every id must exist in the approved bank
        want = list(dict.fromkeys(qids))
        by_id = {r["item"]["qid"]: r for r in bank["items"]}
        missing = [q for q in want if q not in by_id]
        if missing:
            raise ValueError("unknown_qids_in_subset:" + ",".join(missing[:5]))
        rows = [by_id[q] for q in sorted(want)]
        return rows, {"mode": "subset", "requested": len(rows)}
    if full_bank:  # freeze every approved item of this bank as-is (independent paper); no profile/difficulty quota
        rows = sorted(bank["items"], key=lambda row: row["item"]["qid"])
        return rows, {"mode": "full_bank", "requested": len(rows)}
    if type(count) is not int or (count not in {3, 4, 5} if smoke else count not in {30, 50, 100}):
        raise ValueError("smoke_3_to_5_separate_from_exam_30_50_100")
    rows = sorted(bank["items"], key=lambda row: row["item"]["qid"])
    if difficulty != "혼합":
        rows = [row for row in rows if row["difficulty"] == difficulty]
    if len(rows) < count:
        raise ValueError(f"approved_item_shortfall:{max(0, count - len(rows))}")
    if smoke:
        return rows[:count], {"mode": "smoke", "requested": count}
    if profiles is None:
        raise ValueError("existing_profiles_config_required")
    selected = load_profile_registry(Path(profiles)).select(profile, question_count=count)
    cats, diffs = selected.targets(Difficulty(difficulty))
    cells = Counter((x["lab_category"], x["difficulty"]) for x in rows)
    if joint_capacity(cats, diffs, cells) < count:
        raise ValueError("approved_profile_category_difficulty_shortfall")
    result = []
    # Reuse the existing bipartite feasibility check to keep both marginals exact.
    for row in rows:
        c, d = row["lab_category"], row["difficulty"]
        cells[c, d] -= 1
        if cats.get(c, 0) and diffs.get(d, 0):
            cats[c] -= 1
            diffs[d] -= 1
            need = count - len(result) - 1
            if joint_capacity(cats, diffs, cells) == need:
                result.append(row)
            else:
                cats[c] += 1
                diffs[d] += 1
        if len(result) == count:
            break
    if len(result) != count:
        raise ValueError("incomplete_profile_selection")
    return result, {"mode": "exam", "profile_fingerprint": selected.fingerprint, "requested": count}


def prepare_exam(bank_path, review_path, authority_path, out, count, **options):
    bank, review, authority = map(read_json, (bank_path, review_path, authority_path))
    review_sha = verify_gold_review(bank, review, authority)
    rows, selection = choose(bank, count, **options)
    package = {
        "schema": "competition-exam-1",
        "scope": bank["scope"],
        "corpus": bank["corpus"],
        "items": rows,
        "selection": selection,
        "bank_fingerprint": digest(bank),
        "gold_review_fingerprint": review_sha,
        "authority_fingerprint": digest(authority),
    }
    package["exam_fingerprint"] = digest(package)
    write_new(Path(out), package)
    return package


def verify_exam(package, bank, review, authority):
    review_sha = verify_gold_review(bank, review, authority)
    if package["schema"] != "competition-exam-1" or package["scope"] != bank["scope"]:
        raise ValueError("invalid_exam")
    if package["exam_fingerprint"] != digest(
        {k: v for k, v in package.items() if k != "exam_fingerprint"}
    ):
        raise ValueError("exam_changed")
    if (
        package["bank_fingerprint"] != digest(bank)
        or package["gold_review_fingerprint"] != review_sha
        or package["authority_fingerprint"] != digest(authority)
        or package["corpus"] != bank["corpus"]
    ):
        raise ValueError("exam_gold_or_corpus_changed")
    source = {x["item"]["qid"]: x for x in bank["items"]}
    if any(source.get(x["item"]["qid"]) != x for x in package["items"]):
        raise ValueError("unreviewed_exam_item")
    ids = [x["item"]["qid"] for x in package["items"]]
    if len(ids) != len(set(ids)) or len(ids) != package["selection"]["requested"]:
        raise ValueError("incomplete_or_duplicate_exam")
    return package
