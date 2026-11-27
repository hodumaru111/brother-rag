# Day-5 reranker final swap profiles

Worktree C:/dev/brag-a-day5-reranker-final; branch exp/A-day5-reranker-final.
Start 043d766 (PR135). PR136 latest 803e62cd2a26ddfb1831c74dc888e5cb03653322 is
MERGED according to current GitHub metadata. It was read, not copied/cherry-picked.

## Reuse / new work
- Reuse PR136 CrossEncoderReranker int8 implementation, local_files_only=True,
  quantize=int8, cuda, batch_size=4. No reranker implementation, loading, GPU setup
  or old MIX100v2 evaluation was repeated.
- New shared pending parent + BGE/Qwen overlays, check_reranker_profiles.compare_profiles
  checks the complete resolved configs; only model/device/quantize/batch_size may differ.
  candidates, max_chars, max_length and all search/generation/data/selection/attach/subq
  policies must remain identical. Top-level generated name is ignored.
- Dedicated new tests: 6 PASS, including forbidden data/prompt/candidate-count/D2/K
  differences. No external/model imports in validator; AST checks constructor support.

## Current readiness (NOT integrated)
- Both profiles inherit HANDOFF_F2 as a placeholder. Bind the approved final integration
  parent in DAY5_reranker_pending_base.yaml once; BOTH overlays inherit that parent.
- Current code at PR135 lacks quantize support: checker reports NOT READY, even though
  PR136 was merged elsewhere. Do not run Qwen config against this old constructor.
- Final candidate SHA and both model revisions unbound. PR136 does not expose or pass
  a revision argument: recording metadata alone does NOT enforce revision pinning.
- Exact Qwen input template / yes-no logit scoring is delegated to the CrossEncoder
  library/model cache; PR136 itself only calls predict. Template, yes/no semantics and
  model revision are NOT independently verified from local source. Do not assume them.
- PR136 requires GPU int8 optional dependencies sentence-transformers 6.3.0,
  bitsandbytes 0.50.2, accelerate 1.16.0; CUDA torch separately (comment mentions cu130).
  Installed CUDA/torch/VRAM availability and minimum/peak VRAM are NOT measured here.
- Oracle CPU: choose existing BGE profile. C PC GPU: Qwen only after cache/driver/VRAM
  checks performed by owner. GPU availability/contest permission remain unverified.
- Loading failure: PR136 initialization raises; there is NO automatic BGE load fallback.
  Runtime rerank exception retains retrieval order, NOT BGE ranking. Rollback is an
  explicit config switch to BGE and normal controlled restart by operator; not done here.
  A fallback run is not a valid Qwen-vs-BGE comparison and must be labelled separately.

## Reused existing measurements, NOT new candidate estimates
| MIX100v2, original 1 run | Composite | tok/q | P95 |
|---|---:|---:|---:|
| BGE | 82.9 | 3982 | 16.0s |
| Qwen 4B INT8 | 82.6 | 3907 | 13.1s |
No accuracy superiority, candidate-context preservation, GPU memory or repeated
stability claim follows. Final candidate must compare same query/ordered pool/context
hashes, Answer/Evidence/Composite/tokens/P95/VRAM, revisions and fallback status.

## Integration / conflicts / rollback
1. Approved PR133 data + PR135 remain in common ancestor.
2. Approved PR138 (matcher/selection) -> PR139 (request-local provenance) -> chosen
   PR137-derived generation prompt -> freeze BGE final candidate SHA.
3. Reconcile already-merged PR136 pipeline.py quantize forwarding with PR138's
   pipeline.py changes by review. Do not overwrite either side automatically.
4. Bind common parent/revisions, verify current code supports quantize, run config
   checker. These NEW config/script/test/docs files have no direct Claude overlap.
5. Independent actual comparison and operational approval required; outside this task.
Rollback: select existing BGE profile. Nothing is deployed or enabled by this branch.

Reproduce: python scripts/check_reranker_profiles.py
configs/experiments/DAY5_reranker_bge_candidate.yaml
configs/experiments/DAY5_reranker_qwen_candidate.yaml

API/embedding/download/model loads = 0; incremental API cost $0. Next: final static
checks, Draft PR. Existing Gold/replay/accuracy evaluations were not repeated.


Draft: https://github.com/hodumaru111/brother-rag/pull/141 (base PR135).
Related: PR139 request provenance and PR140 PR137-derived generation candidate.
Profiles/checker implementation 71560f8. Final HEAD adds this handoff note only.
Final SHA/revisions/code-forwarding/template verification remain unbound; checker
intentionally reports NOT READY. Six new tests passed; no old evaluation repeated.
