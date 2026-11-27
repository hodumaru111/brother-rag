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
