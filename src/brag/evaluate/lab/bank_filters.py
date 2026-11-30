"""Candidate bank filters reuse the existing allocation/profile feasibility engine."""

from __future__ import annotations

from collections import Counter

from .contracts import CATEGORIES
from .rule_questions import CONTENT_DOMAINS

SUPPORTED_CATEGORIES = CATEGORIES


def filter_bank(candidates, *, domains=(), tags=(), models=(), exclude_variants=True):
    if not set(domains) <= set(CONTENT_DOMAINS):
        raise ValueError("unknown_content_domain")
    result, seen = [], set()
    for c in candidates:
        if domains and not set(domains) <= set(getattr(c, "domains", ())):
            continue
        if tags and not set(tags) <= set(getattr(c, "tags", ())):
            continue
        if models and not set(models) <= set(c.sidecar.applicable_models):
            continue
        key = getattr(c, "independent_fact_id", "") or c.question.qid
        if exclude_variants and key in seen:
            continue
        seen.add(key)
        result.append(c)
    return tuple(result)


def preview_bank(
    registry,
    profile,
    *,
    corpus,
    candidates,
    source_records=(),
    domains=(),
    tags=(),
    models=(),
    difficulty=None,
):
    from .contracts import Difficulty
    from .exam_profiles import preview_profile

    selected = filter_bank(candidates, domains=domains, tags=tags, models=models)
    result = preview_profile(
        registry,
        profile,
        corpus=corpus,
        candidates=selected,
        source_records=source_records,
        difficulty=difficulty or Difficulty.MIXED,
    )
    # Tags/domains are factual metadata filters, not an official-day prediction.
    result["generator_status"] = {c: "IMPLEMENTED" for c in SUPPORTED_CATEGORIES}
    result["tag_filtering_status"] = "METADATA_FILTER_NOT_OFFICIAL_THEME"
    result["filtered_count"] = len(selected)
    result["filter_coverage"] = {
        "domains": dict(Counter(d for c in selected for d in getattr(c, "domains", ()))),
        "models": dict(Counter(m for c in selected for m in c.sidecar.applicable_models)),
        "tags": dict(Counter(t for c in selected for t in getattr(c, "tags", ()))),
    }
    result["unfilled_model_filters"] = [
        m for m in models if not any(m in c.sidecar.applicable_models for c in selected)
    ]
    result["unfilled_domain_filters"] = [
        d for d in domains if not any(d in getattr(c, "domains", ()) for c in selected)
    ]
    result["unfilled_tag_filters"] = [
        t for t in tags if not any(t in getattr(c, "tags", ()) for c in selected)
    ]
    result["unverified_profile_focus_tags"] = sorted(set(profile.focus_tags) - set(tags))
    result["dimension_shortfall"] = {
        name: {key: max(0, profile.question_count - len(selected)) for key in keys}
        for name, keys in (("models", models), ("domains", domains), ("tags", tags))
    }
    result["approved_dimension_shortfall"] = {
        name: {
            key: max(0, profile.question_count - result["allocation"]["approved"]) for key in keys
        }
        for name, keys in (("models", models), ("domains", domains), ("tags", tags))
    }
    result["profile_can_construct"] = (
        result["allocation"]["can_construct"] and not result["unverified_profile_focus_tags"]
    )
    # Preview never supplies questions or bypasses the approval/freeze gate.
    return result
