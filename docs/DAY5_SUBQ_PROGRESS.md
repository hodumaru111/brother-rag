# DAY5 SUBQ progress

Base: PR #135 / 043d766a50468230222eef514fb6477df111af72.
Branch: exp/A-day5-subq-completeness. No #136 integration.

## Last completed: STEP 1
- Added `src/brag/subq/{__init__,requirements}.py`: reuse exact decompose list;
  request-local immutable requirements, shared matcher injection, UNKNOWN metadata.
- Inspected only decompose, _search_queries and existing suff_gen.subq hook.
- Existing subq appends queries via process-global monkeypatch; NOT enabled/repeated here.
- Legacy subquery_ranked compresses failed searches, so positional linkage is unsafe.
- Validation: source contract inspected; tests pending STEP 4.
- Next: explicit query-ID provenance and conservative evidence tracking.
- Known limitation: search rewrites do not establish exhaustive user requirements.

## Last completed: STEP 2
- Added `tracking.py`: explicit query identity, candidate/context availability,
  typed Chunk/RetrievalHit boundaries and semantic verifier callback.
- No ranking, score thresholds, model/attribute matching engine or selection changes.
- Missing provenance stays UNKNOWN; invalid callback witnesses cannot assert support.
- Validation: provenance contract checked against _search_queries; unit tests pending.
- Next: pure ESG subq hint and conservative answer diagnostics.
- Environment: first commit hook hit Windows cp949 output; PYTHONUTF8=1 resolves it.
