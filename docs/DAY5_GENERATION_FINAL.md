# Day-5 generation final candidate

Start: 043d766 / PR135. Worktree C:/dev/brag-a-day5-generation-final,
branch exp/A-day5-generation-final.

## Reuse vs new work
- Reused latest PR137 v17 at 7acb6a290b5824b713f1eb54d3d6c09150bd21bb.
- New v17_subq_safe is that template with ONLY rules 2/5/7/8 replaced:
  remove duplicate style instructions; prevent incomplete-list FALSE/dash; explicit
  AND/OR/NOT three-state policy; retain conditions/footnotes and evidence priority.
- Original v16 and PR137 v17 untouched. No logic engine/parser, pipeline or matcher
  changes. Existing system template, deterministic hint, subq hint and evidence retain
  separate roles; hints do not create evidence. Existing attach is unchanged.
- Shared F2 inherited by DAY5_generation_safe_candidate.yaml; only prompt_version
  differs after full config resolution. Final F4/F6 parent still to be selected.

## Offline validation
- New contract tests: 3 PASS. They verify templates/policies/config isolation, NOT
  generation accuracy. Full previous suites/replays were not repeated.
- Fixed instructions (comments removed, placeholders empty):

| source | chars | UTF8 bytes | estimated tokens |
|---|---:|---:|---:|
| v16 | 718 | 1596 | 532 |
| PR137 v17 | 873 | 1969 | 657 |
| derived candidate | 835 | 1871 | 624 |

- Estimate ONLY: ceil(UTF8 bytes / 3), configured via --bytes-per-token 3; not an LLM
  tokenizer and NOT provider usage. Candidate fixed bytes -5.0% vs v17, +17.2% vs v16.
  No full-request token saving or accuracy improvement is claimed.
- Script audit_generation_prompt.compare accepts identical context/hint files and
  prints lengths only; no PDF text/answers committed, no model/tokenizer download.
  Reproduce: python scripts/audit_generation_prompt.py <v16> <v17> <candidate>
  --bytes-per-token 3 [--context <same file>] [--hint <same file>].
- Local measurement caught PowerShell Unicode pipe encoding; corrected before commit.

## Integration / conflicts / rollback
- Stack on PR135. Apply approved PR138 first, PR139 search observation second, then
  this distinct prompt/config. PR133 data and PR135 attach/reason remain inherited.
- No direct Claude file overlap: only a new prompt, new config, script, test, this doc.
- Do not auto-merge PR137: use this derived file or the reviewed C template, never
  overwrite both versions. Set generation.prompt_version back to v16/v17 to rollback.
- Need independent representative generation/regression assessment before adoption;
  current API/embedding/model downloads 0; incremental API cost $0.

Final increment: same synthetic context/hint files (50 total characters including
file markers/newlines), provider-token estimate v16 550 / v17 675 / candidate 642,
rendered chars 768 / 923 / 885. Exact chars/bytes, heuristic tokens only; no real
context truncation/performance inference. Original #137 instruction structure reused.
Commit fbae6c2 contains candidate and 3 passing contract tests. No old tests/replays
repeated. GNU make remains unavailable; new files pass Ruff and commit guards.


Draft: https://github.com/hodumaru111/brother-rag/pull/140 (base PR135).
Related preparation: PR139 search provenance, PR141 reranker swap profiles.
Candidate implementation fbae6c2, equal-input audit 210a117. Final HEAD is this
small documentation commit; use git rev-parse HEAD. Do not repeat completed tests.
Actual generation accuracy/independent regression and final parent binding remain.
