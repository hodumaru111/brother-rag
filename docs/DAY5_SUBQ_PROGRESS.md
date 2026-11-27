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

## P1/P2 complete (offline, 2026-11-27)
- Dedicated safety tests: **43 passed** (0.27s), including failed-query compression,
  model mixing, equal-number/different-condition UNKNOWN, AND/OR metadata,
  partial answers, local omission, explicit opposition and default OFF.
- Model scope must be covered by witness Chunk.applicable_models before a verifier
  verdict is accepted. CONFLICT maps to CONTRADICTED; MISSING is an omission state,
  never inferred from absent feature-list entries. No Gold/answer corrections used.
- `scripts/audit_subq.py` reuses schema-validated RunRecord; qid is only a join key
  for original question text, never passed into the algorithm. All failures retained.

| Existing MAX30 arm | records | reconstructed requirement fragments | source-linked | SUPPORTED / CONTRADICTED / UNKNOWN | citation outside recorded hits | added context chars |
|---|---:|---:|---:|---|---:|---:|
| F1 m1 | 30 | 101 | 0 (0%) | 0 / 0 / 101 | 0 | 0 |
| F1 m2 | 30 | 98 | 0 (0%) | 0 / 0 / 98 | 1 | 0 |
| F2 m1 | 30 | 99 | 0 (0%) | 0 / 0 / 99 | 1 | 0 |
| F2 m2 | 30 | 98 | 0 (0%) | 0 / 0 / 98 | 0 | 0 |

- Total 120 records / 396 serialized fragments; all lack verified query provenance.
  F2 m1 includes one timeout, retained in the 30-record denominator.
- These are traceability counts, NOT accuracy or official grades. Serialization
  fragments are not certified exhaustive semantic requirements (literal pipes may
  be ambiguous). No API calls or embedding/model downloads.
- Partial-evidence count, semantic omission diagnosability, wrong-link detection and
  semantic false-positive rate: NOT_MEASURABLE. Zero confirmed omissions/conflicts
  means no adjudication was possible, NOT perfect answers.
- Two citations outside recorded retrieval may be companion sources; no false-answer
  conclusion is made without final context. No raw response/ID/body is committed.
- Reproduction: `python scripts/audit_subq.py --records <completed-run>/records.jsonl
  --questions eval/day5_dev_v3.jsonl`. Completed input directories:
  `C:/dev/brag-a-day5-sufficiency/.cache/suff/runs/{f1_m1,f1_m2,f2_m1,f2_m2}/<run>/`.
  Local aggregate: `.cache/subq_replay_summary.json` (not committed).
- Next: final whole-suite/Ruff checks once, integration example and Draft PR.

## P3 integration contract and rollback

### Responsibilities and compatible contracts
- `requirements.build_plan(question, decompose_result[0], describe=...)` consumes the
  actual decompose list. Keep original query at index 0. No new decomposition call.
- Requirement: stable request-local ID, text, extracted models, attributes,
  subattributes, constraints, units, kind, operator. Unknown metadata stays empty or
  UNKNOWN; common F4/F6 parser supplies semantics. No local alias/attribute dictionary.
- `tracking.QuerySource(requirement_id, exact_query, candidate_ids)` must be emitted
  by the actual successful query caller. A search failure retains its identity or
  has no source. NEVER zip legacy subquery_ranked with query strings.
- `trace_evidence(plan, hits, context_chunks, sources, verifier)` takes existing
  schema Chunk/RetrievalHit objects; returns IDs, available/unavailable sets,
  states and reason codes. It never sorts, selects, adds, removes or compresses hits.
- Semantic `EvidenceVerifier(requirement, tuple[Chunk,...]) -> Check` must verify the
  complete requirement (model, attribute/subattribute, condition, unit, operator).
  Non-UNKNOWN needs local witness IDs and reason; missing fact/list entry is UNKNOWN.
  State.CONFLICT is the existing contract's CONTRADICTED; State.MISSING is reserved
  for an externally verified missing requirement, not a negative product feature.
- `AnswerVerifier(trace, PipelineResult) -> AnswerCheck` supplies verified answer span
  for support/conflict, or verified omission with reason/witness IDs. Exact span
  membership checks provenance only, never semantic truth. No regeneration follows.
- `render_subq` is pure and OFF by default, reuses query text without injecting fact
  values. `diagnose` never changes PipelineResult or certifies global completeness.
- Diagnostic reasons must be short reason codes, not PDF excerpts; no body is copied
  into RetrievalHit/RunRecord or API output. New DTOs are internal diagnostics only;
  core schema/API contracts are unchanged.

### F4/F4b/F5/F6 compatibility, no cherry-pick
- Read-only reviewed F4 select.Requirement(model,clause,state,chunk_ids,status),
  engine.Plan/Clause/Verdict, match dimension gate, Reasoner.prepare and relation
  retriever interface. Engine Plan's op can populate our operator; Clause.qualifier
  can populate constraints; fact Cell units require explicit common-parser binding.
- `common.observe_selector(req, row)` is a structural bridge with an explicit caller
  binding. It preserves row provenance as FACT sources, not query-search sources.
  SATISFIED means at least one source is in context; TRUE/FALSE is clause truth,
  not whole-question completeness. Both remain UNKNOWN here until verified.
- `match.compatible` alone is not a semantic verifier; select.assess alone is not
  a sufficient-evidence check. Do not wrap either as unconditional SUPPORTED.
- Overlap: selector and ESG both carry requirements. Reuse common parsed metadata,
  bind stable IDs at the integration caller, keep selector mutation out of our
  frozen DTOs. Do not construct another matcher or reimplement selector logic.
- Current changed paths are NEW `src/brag/subq/`, one script/test/progress document:
  no direct conflicts with reason/{match,engine,select,hook}.py, retrieve/relation.py,
  pipeline.py, existing suff_gen attach, D2, reranker or compression.
- Expected integration conflict: the shared caller deciding when to capture original
  decompose output, successful-query identities and final context after selection.
  Existing process-global ESG monkeypatch is NOT installed or expanded here.
- No F4-F6 commits imported; F6 running records excluded. #136 not imported/downloaded.

### Connection example (future integration, no pipeline changes in this PR)
```python
# The caller already owns `queries` returned by decompose, successful-query sources,
# original hits, final context chunks, result, and separately reviewed verifiers.
from brag.subq.requirements import build_plan
from brag.subq.tracking import trace_evidence
from brag.subq.completeness import diagnose, render_subq

if cfg.get("optimization", {}).get("subq", {}).get("enabled", False):
    plan = build_plan(question, queries, describe=shared_describe)
    traces = trace_evidence(plan, hits, context, sources, shared_evidence_verifier)
    # Optional hint BEFORE generation is a separate explicit opt-in; never repair.
    hint = render_subq(plan, enabled=False)
    report = diagnose(traces, result, tuple(c.chunk_id for c in context), shared_answer_verifier)
    # report is diagnostic only; preserve result.answer/status/citations/usage.
```
No config file is changed. With the gate absent/OFF, no hint, verifier or diagnostics
are run. For offline stored results use adapters.from_result; its serialized source
is deliberately ineligible for hints even if enabled=True.

### Recommended integration order / remaining mandatory work
1. Review/merge dependency PR #135 through team process; review this independent module.
2. Choose F4-F6 based on B's results; do not assume latest is best. Add explicit
   per-successful-query identity trace in a SEPARATE integration change.
3. Bind common semantic parser/verifier without selector SATISFIED -> SUPPORTED
   shortcuts; include model/condition/unit/AND-OR and complete-list negative proofs.
4. Run shadow diagnostics first, then separately evaluate optional subq hints on
   approved regression/held-out sets; extra calls are NOT authorized in this task.
5. Verify API usage/citation contracts and request-local concurrency before enabling.
Rollback: leave optimization.subq.enabled absent/false and remove the caller hook;
existing query/answer/attach/retrieval behavior is untouched. No data migration.

### Success / deferred
- Success: isolated implementation, legacy loss marked, conservative contract tests,
  offline traceability audit; zero new LLM/embedding calls.
- Deferred: semantic accuracy gain, omission detection on legacy records, real hint
  effect and shared-verifier integration. These require trace instrumentation and
  independent validation, not guessed mappings or a new matching engine.

## Final validation and commit history
- Final whole-suite run: **847 passed, 1 skipped in 24.45s** (includes 43 subq tests).
- Final Ruff check/format: PASS (125 files formatted); forbidden-file check PASS;
  all existing eval JSONL schema checks PASS. No new dependency installed.
- `make check` could not start: GNU make is not installed in this Windows environment.
  Executed the exact Makefile recipes directly with existing Python/ruff/pytest:
  forbidden -> ruff check -> ruff format --check -> validate eval -> pytest -q.
  Full check output is local `.cache/subq_final_checks.json`, not committed.
- Implementation commits: 88300ac (STEP 1), 5d651d2 (STEP 2), 04884d1 (STEP 3),
  6083c09 (loss-aware adapter, selector bridge, initial 33 tests),
  305b4c8 (43 safety tests and F1/F2 audit). Final documentation commit follows.
- Completed files/functions: requirements.build_plan; tracking.trace_evidence;
  completeness.render_subq/diagnose; adapters.from_result; common.observe_selector;
  scripts/audit_subq.audit; tests/test_subq.py.
- No protected schema/metrics, pipeline, retrieval/selection, common matcher, facts,
  data/config, Gold or existing ESG attach implementation was changed.
- Draft PR is stacked on PR #135 (`exp/A-day5-sufficiency`) to show only these changes.
  Merge requires normal team review; no main merge/deployment/submission performed.
- Remaining: integration caller identity trace, common semantic verifier binding,
  independently validated opt-in hint effect, final team review/CI. No blocking
  implementation errors known; semantic measurements remain explicitly unavailable.

## Draft registered
- Draft PR: https://github.com/hodumaru111/brother-rag/pull/139
- Base: exp/A-day5-sufficiency / 043d766 (PR #135 dependency); 9 changed files only.
- Published implementation/docs HEAD: cc4676d9aea3d60698be6a3a570efc9995f202e2.
- Final small commit records this PR link; get exact final HEAD with `git rev-parse HEAD`.
- CI/team review remains a PR-stage check. Do not merge before required approvals.
- Resume: read this file + git status/log, then work on the remaining integration
  caller/semantic binding only when separately authorized. Do not repeat the 120-record
  audit or full tests without new code changes. No running F6 process was touched.

## Acceleration A checkpoint
- Start 0267dbe. Added execution.ObservedPipeline + capture_queries: actual search
  attempt IDs allocated before execution; failures/empty/duplicate queries preserved.
- No pipeline.py/global hook changes. Disabled subclass delegates unchanged.
- semantic.SemanticEvidence + semantic_adapter is an explicit common result contract;
  no duplicated matcher or selector TRUE/FALSE -> support conversion.
- boundaries.diagnose_boundaries separates search, selection, delivered-context loss
  and answer diagnosis. Actual delivered text + verifier required for compression loss.
- Need dedicated new tests and final validation; old replay not repeated.

## A completed increment / integration sequence
- Reused unchanged #139 requirement/diagnosis/replay contracts and original 43 tests;
  old 120-record replay and Gold review2 were NOT repeated.
- New files: execution.py (ObservedPipeline, capture_queries, Capture.context/sources/
  membership), semantic.py (SemanticEvidence, semantic_adapter), boundaries.py
  (diagnose_boundaries), tests/test_subq_execution.py.
- New tests: 18 passed across initial 13 verifier/boundary cases, repaired 3 fake-search
  setup cases, and 2 extra unattempted/context-isolation cases. Setup errors were in
  test fixture injection only (explicit fake store and FakeBackend now supplied).
- Search attempt IDs are assigned before search; duplicate query text keeps different
  IDs, failed/empty/not_attempted events remain explicit, duplicate candidates dedupe
  only within recorded stage IDs. Original retrieval behavior/allowlist preserved.
- Synthetic 5-query batch: 3 success, 1 failed, 1 empty; all 5 query IDs preserved.
  Original-query failure keeps later queries as not_attempted; no invented execution.
- This is actual pipeline _search/_search_queries observation using fake retrieval,
  not an actual document-search accuracy experiment; no new LLM/backend calls.

### Exact future caller connection (no global patch, no pipeline.py edit)
```python
from brag.subq.execution import ObservedPipeline, capture_queries

pipeline = ObservedPipeline(
    cfg, retriever=existing_retriever, store=existing_store, llm=existing_client
)
with capture_queries(
    enabled=cfg.get("optimization", {}).get("subq", {}).get("enabled", False)
) as cap:
    result = pipeline.answer(question, existing_deadline)
# cap.plan uses the existing decompose output seen during _search_queries.
# cap.sources(final_stage) links exact query IDs/requirement IDs to actual candidates.
# The owner of selection/generation must call this at their reviewed boundary:
# cap.context(selected_ids=..., delivered=actual_post_compression_chunks,
#             citations=tuple(result.citations))
# Without this boundary, selection/delivery/citation membership remains None.
```
- Do not use the original store body as 'actual delivered context' after compression.
  No delivered text -> no compression-loss assertion. A verified raw requirement with
  missing selected witness is selection_excluded; search-empty is not corpus absence.
- Common evaluator adapter retains model/attribute/subattribute/value/condition/unit/
  polarity/scope/witness fields. It requires explicit semantic state, same requirement
  binding and local witness IDs. SATISFIED/TRUE/FALSE conversion is still prohibited.
- The common matcher/engine is evolving: actual engine-to-SemanticEvidence binding is
  pending final contract review, not claimed as completed shared semantic validation.
- New generation (B) derives only v17 rules 2/5/7/8, no prompt rewrite. Reranker (C)
  reuses PR136 via swap configs only; current PR135 constructor cannot use quantize.
- Data lineage: PR135 and PR133 d3d977c have identical manifest blob
  7291e5e908bf15c0e341ac088a9344fa3995b87f and configs/base.yaml blob
  a13e078d4a2bab60a4467081b0428a8c886e68eb. PR133's shared data mapping is preserved.
- Recommended order: approved PR133/135 -> safe PR138 -> updated PR139 observation
  caller -> approved PR137-derived prompt -> freeze BGE candidate -> PR136 forwarding
  reconciliation + paired Qwen config comparison -> separate operational decision.
- Direct common-file overlap: none among new A/B/C files or Claude's engine/matcher/
  selector changes. Integration hot spot is PR136 vs PR138 pipeline.py; manual review
  required. Do not auto-overwrite either implementation. No merge/deployment done.
- API/embedding/download counts = 0, incremental cost $0; conditional repair remains
  uninstalled/OFF. Actual independent accuracy/hint effect still UNVALIDATED.


## Final preparation handoff
- A PR139: https://github.com/hodumaru111/brother-rag/pull/139 (implementation 1683edf).
- B PR140: https://github.com/hodumaru111/brother-rag/pull/140 (candidate 210a117).
- C PR141: https://github.com/hodumaru111/brother-rag/pull/141 (profiles 71560f8).
- Newly validated cases: A18/B3/C6; existing completed suites/replays/Gold not repeated.
- All remain Draft, base PR135. No automatic merge or deployment; capture generation
  boundary/common semantic binding and final candidate selection still require review.
- Resume only unfinished integration; API/embedding/download counts 0, cost $0.
