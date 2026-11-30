"""Read an explicitly selected local candidate pool; never calls an Adapter."""

from __future__ import annotations

import json
from pathlib import Path

from .candidate_validation import SourceVerification
from .corpus import CorpusDocument, EvidenceReference, SourceCorpus
from .exam_profiles import ProfileError
from .providers import Candidate, ResponseQuestion
from .review import GoldSidecar, KeyFact, Origin, Provenance, ReviewEvent, ReviewStatus


def load_profile_pool(
    path: Path,
) -> tuple[SourceCorpus, tuple[Candidate, ...], tuple[SourceVerification, ...]]:
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        c = dict(obj["corpus"])
        c["documents"] = tuple(
            CorpusDocument(**{**doc, "applicable_models": tuple(doc["applicable_models"])})
            for doc in c["documents"]
        )
        corpus = SourceCorpus(**c)
        candidates = []
        for item in obj["candidates"]:
            if "task" in item:
                from .rule_questions import rule_candidate_from_dict

                candidates.append(rule_candidate_from_dict(item, corpus))
                continue
            item = dict(item)
            s = dict(item.pop("sidecar"))
            provenance = dict(s["provenance"])
            provenance["origin"] = Origin(provenance["origin"])
            s["provenance"] = Provenance(**provenance)
            s["applicable_models"] = tuple(s["applicable_models"])
            s["status"] = ReviewStatus(s["status"])
            s["history"] = tuple(
                ReviewEvent(**{**event, "status": ReviewStatus(event["status"])})
                for event in s["history"]
            )
            s["key_facts"] = tuple(
                KeyFact(
                    key["fact_id"],
                    key["text"],
                    tuple(
                        tuple(EvidenceReference(**ref) for ref in option)
                        for option in key["support_options"]
                    ),
                    tuple(key.get("applicable_models", ())),
                )
                for key in s["key_facts"]
            )
            item["question"] = ResponseQuestion(**item["question"])
            item["sidecar"] = GoldSidecar(**s)
            item["sidecar"].validate(corpus)
            candidates.append(Candidate(**item))
        records = tuple(
            SourceVerification(
                **{
                    **record,
                    "applicable_models": tuple(record["applicable_models"]),
                    "references": tuple(EvidenceReference(**ref) for ref in record["references"]),
                }
            )
            for record in obj["source_records"]
        )
        return corpus, tuple(candidates), records
    except (KeyError, TypeError, ValueError) as exc:
        raise ProfileError("invalid_or_forbidden_candidate_pool") from exc
