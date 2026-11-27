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

## Last completed: STEP 3
- Added `completeness.py`: opt-in pure subq hint; no repair/generation/answer edits.
- Empty answers with verified requirement evidence have a structural omission.
- Other omission/conflict findings require injected semantic verdicts with local witnesses;
  affirmative/conflict answer verdicts also require an existing answer span.
- Unknown evidence never implies an unsupported answer; global completeness stays UNKNOWN.
- Out-of-context citation IDs are structural diagnostics, not false-answer verdicts.
- Validation: no LLM imports/calls, no shared hooks installed; tests next.

## Resume checkpoint (P0 complete; P1/P2/P3 in progress)
- Preserved HEAD 04884d1 and existing uncommitted adapters/tests; no rewrite of implementation.
- `adapters.from_result` completed; serialized query boundaries are unverified and
  never zipped to legacy subquery_ranked. Existing 33 dedicated tests passed before resume.
- Added optional subattributes/units/operator metadata; common parser supplies values.
- F4 contracts read only: select.Requirement is model/clause/state/IDs/status,
  engine.Plan carries op and unresolved fields; match.compatible is a dimension gate,
  not a complete semantic evidence validator.
- `common.observe_selector` preserves an explicitly bound row but leaves UNKNOWN;
  selector SATISFIED / engine TRUE must not be promoted to semantic support.
- Next: missing safety tests, F1/F2 offline aggregate, final Ruff/pytest, Draft PR.
