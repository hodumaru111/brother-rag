# DAY5 FINAL INTEGRATION

상태: **목표 미달**. 같은 구성에서 Composite 90 이상·MAX30 LLM 토큰 100,000 이하의 동시 달성을 입증하지 못했다. 내부 사실 단위 채점이며 공식 점수가 아니다.

## 수정 완료 기술과 실측 결과

main 기준 c6ce518325e2201600b63339de0fe117621e7a15. 기존 worktree exp/A-day5-final-integration에서 재개했고, 공통 v3 #132를 의존성으로 통합했다. 다른 worktree·main·서버·공식 제출은 변경하지 않았다. B P1 탐색은 종료·제외했다.
기존 실제 B2 hook·ACC 관계 매핑 33개/확장 13개는 재조사하지 않았다. d71e171의 Compact Meta, B2 동적 조립을 기본 OFF로 보존했다. S2는 단일 대상 모델·짧은 비복합 조회만 분해를 생략하며 모델 추출은 brag.models를 사용한다.

| MAX30 구성 | 시도 | Answer | Evidence | Composite | 최저 회차 | 문항별 최저 평균 | LLM tok/회 |
|---|---:|---:|---:|---:|---:|---:|---:|
| S0 v13 | 30 | 71.7 | 76.9 | 73.25 | 73.25 | 73.25 | 134,296 |
| B2+수정 X5 | 60 | 67.2 | 78.2 | 70.51 | 69.14 | 68.06 | 113,765 |
| S2+기존 선택적 인용 복구 | 60 | 66.2 | 73.3 | 68.38 | 67.28 | 63.19 | 124,744 |

전체 B2+X5는 2회 독립 생성·채점 후 미채택. 같은 12문항에서 ACC+B2 57.4, B2 56.7, X6 결합 58.5로 실패 조합은 재실행하지 않았다. 정확히 복원한 Compact Meta는 v13 결합 46.2/B2 결합 59.7로 미채택. 초기 범례형 메타 변형 63.0은 원래 Compact Meta와 다른 변형으로 따로 보존했다. v15/v16 lean은 대표 47.0/47.4로 미채택.

## LLM 호출 단계별 사용량

| 구성 | 단계 | 호출 | 입력 토큰 | 출력 토큰 | USD | 기술 재시도 |
|---|---|---:|---:|---:|---:|---:|
| S0 v13 | rewrite | 30 | 7,917 | 1,614 | 0.001599 | 0 |
| S0 v13 | generate | 30 | 112,557 | 12,208 | 0.017360 | 0 |
| S2+기존 선택적 인용 복구 | rewrite | 38 | 10,100 | 2,155 | 0.002087 | 0 |
| S2+기존 선택적 인용 복구 | generate | 60 | 212,332 | 24,902 | 0.033684 | 0 |
| S2+기존 선택적 인용 복구 | query_embedding | 117 | 3,260 | 0 | 0.000065 | 0 |

S0는 30문항 모두 분해 1회+최초 생성 1회였다. 분해에서 반환되는 여러 하위질의는 검색어이며 별도 LLM 재질문 호출이 아니다. 의미적 재질문 기능은 없고, S0의 검증/인용 재생성 실호출은 0회다. S1은 verify·citation_repair를 끈 생성 1회 설정으로 보존했으며 정상 경로가 같아 재평가하지 않았다. S3는 기존 generator의 유효하지 않은 인용·남은 시간 조건에서만 1회 복구하는 경로다. 네트워크/5xx 기술 재시도(call_with_retry)와 구분하며 이를 끄지 않았다.
초안 검증 후보는 12문항 중 추가 호출 9회(other), 추가 입력 29,483·출력 4,265 토큰. Composite 61.9→63.2, 토큰 52,602→87,611. 추가 호출 문항 중 비교상 개선 2/9·악화 1/9·동일 6/9였지만 최초 초안을 저장하지 않아 순수 교정 효과와 생성/채점 편차를 분리할 수 없다. 조건 없는 추가 검증은 채택하지 않았다.
후속 호출은 같은 컨텍스트를 다시 전송한다. 추가 질문 호출은 관측되지 않았다. 동결 컨텍스트 선별 평가는 재작성·질의 임베딩을 재호출하지 않았고 논리적 prefix 토큰을 별도 합산했다. 최종 S2는 실제 검색·재작성·리랭킹·생성 전체 독립 2회이며 질의 벡터만 해시 캐시로 재사용했다. 표의 LLM 목표 토큰은 임베딩을 제외하며 임베딩은 별도 계량했다.

## 최유망 구성과 독립 검증

S2의 MAX30 기준선 대비 Composite 변화 -4.88점, 회당 LLM 토큰 124,744 (-7.1%). 영향 11문항 중 3개 하락·8개 동일, 평균 변화 -8.03점이었다. 정책 미변경 19문항도 평균 -3.05점 변해 검색/생성/채점 편차와 순수 생략 효과를 완전히 분리할 수 없다.

| 구성 | 숫자 회수 | 필수 사실 충족 | 복합 문항 완전 충족 | Hit@5 | 부당 거부 | 근거 없는 답 | P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| S0 v13 | 82.7 | 73.2 | 31.6 | 96.4 | 2 | 1 | 15433 |
| S2+기존 선택적 인용 복구 | 76.9 | 67.4 | 36.8 | 96.4 | 4 | 2 | 18931 |

숫자 회수는 기존 정답 문장 숫자 문자열 근사다. 필수 사실은 고정 key_facts 단위, 복합 완전 충족은 category=compound의 모든 사실 Answer=1이다. 실패·타임아웃·채점 오류를 0점으로 전체 분모에 남긴다. 부당 거부/근거 없는 답은 총 시도 건수이며 반복 구성과 단일 기준선의 분모가 다르다. 동결 평가 지연과 실제 파이프라인 지연은 직접 동일시하지 않는다.
| 독립 실행 MIX2(39문항; 과거 개발셋) | Answer | Evidence | Composite | LLM 토큰 |
|---|---:|---:|---:|---:|
| S0 | 73.5 | 66.9 | 71.52 | 191,743 |
| S2 | 72.2 | 65.6 | 70.24 | 182,434 |
이번 v3 튜닝 전에 기존 MIX2 원본/Gold와 고정 해시 유형별 선택 규칙으로 동결했다. 과거 B2 개발에 사용한 이력이 있는 개발셋이므로 미관측 블라인드 성능으로 주장하지 않는다. S2 미변경 30문항의 응답·채점은 S0와 정확히 같은 경로여서 재사용했고 영향 문항만 새로 호출했다. 이는 추가 독립 2회 반복으로 주장하지 않는다. Gold·문항·채점 규칙을 결과에 맞춰 바꾸지 않았다.

## 최종 추천 및 재현

기본 운영값은 유지한다. S2도 전체 점수 하락으로 미채택하며 호출 절감 연구용 옵트인으로만 제공한다. B2·ACC·X6·수정 X5·Compact Meta·무조건 초안 검증을 억지로 결합하지 않는다. 남은 병목은 모델별 표 값 오귀속, 충분한 컨텍스트에서의 누락/판정, 부당 전체 거부, 긴 최초 생성 컨텍스트다. 이를 감추려고 평가 기준을 완화하거나 문항별 코드를 넣지 않았다. Claude의 Oracle/새 Coverage-aware Selection은 구현하지 않았다.
이번 작업의 원본 재사용분을 제외한 계량 호출 982회(채점 281·질의 임베딩 299 포함), 입력 1,377,488·출력 203,325, 실측 비용 $0.238664. 실패 시도도 남겼으며 키는 기록하지 않았다.
코드: src/brag/generate/llm_steps.py(can_skip_decomposition), pipeline.py의 rewrite gate, context_format.py의 실제 B2/Compact Meta. 설정: configs/experiments/DAY5_s2_v13.yaml. 새 옵션이 없는 기존 설정은 불변이다.
데이터: data/processed/chunks_sub400o3p_tf_af_bro_v3_d0.jsonl(3,099, SHA 98bd60667e277e12d18eb2d57694824c4ad0a4346965fd018ab3bb5ebbb9acde), data/index.sub400o3ptf_af_bro_v3_d0. 원본 6종 1,122쪽, 기존 3,055청크·벡터 재사용. 신규 모델 다운로드·색인 재임베딩 없음.
```powershell
python -m brag.run --config configs/experiments/DAY5_s2_v13.yaml --eval <승인된 평가셋> --out <새 출력경로>
# 로컬 하네스: 완료 문항/채점은 건너뛰며 원본은 .cache/integration/에 보존
python -m day5_integration.native --config configs/integration/native_s2.yaml --eval .cache/integration/max30.jsonl --name final_s2 --rounds 2
python -c "from day5_integration.report import finalize; finalize()"
```
상세 지표·호출 원장: .cache/integration/final_results.json, 각 runs/native 하위 records.jsonl·judge_calls.jsonl. 공통 v3 의존성 통합 후 make check 790 passed/1 skipped 및 커밋·푸시 훅 통과. CI는 Draft PR #134에서 확인한다. 원문·청크·색인·원본 응답·키는 커밋하지 않았다.

## Final preparation checkpoint (2026-11-27)
- Existing worktree/branch reused, start 5156576. Preserved 33 untracked files in
  .cache/final-preparation/preexisting-untracked.zip + SHA manifest; not staged.
- Integrated latest main 0994ba7 (already includes PR136), PR133 d3d977c,
  PR135 043d766, PR139 cb1257f, PR140 6f41d66, PR141 d660859 as merge dependencies.
  PR138 6913253 is NOT merged, approved or considered final.
- New connections only: build_pipeline opt-in ObservedPipeline; capture created INSIDE
  answer worker; selection snapshot before context strip/select; generation snapshot
  after exact build_prompt and before client.complete; final citations after response.
  Default OFF preserves existing class/prompt/response. No new LLM call/hint/repair.
- Delivered Chunk bodies are normalized exactly as current prompt formatter and
  checked against built input; unknown transformations leave delivery UNKNOWN.
  Only IDs/hashes/state metadata are serialized. Changed body hash != semantic loss.
- Semantic adapter injection point: ObservedPipeline.bind_subq_verifiers, existing
  semantic.SemanticEvidence/semantic_adapter and boundaries diagnostics. No common
  engine is imported/rebuilt; actual shared binding remains pending final PR138.
- New test_final_preparation: **7 passed in 0.63s**, factory, worker context capture,
  OFF equivalence, transformed-body hashes, unknown delivery, paired configs and
  preserved PR136 quantize forwarding. Old suites/replay/Gold scores not repeated.
- Prepared portable bge_v16/bge_v17 shadow configs; only prompt_version differs.
  PR141 shared parent now points to this BGE preparation base. Qwen NOT executed.
- Reused/copied existing D1 chunks+index into missing local targets, source untouched:
  3299 chunks / index count3299, chunks SHA
  d36f9127cc9df1ce16197afef23478032335d4675cacc4d7c13e68fa9a516fc3;
  facts SHA a8fa1439dc46c348346bb88713506f0cd0cd1f197ef4a5639c040b738b75670f.
  Index metadata matches chunk SHA; no re-embedding or model download. Data ignored.
- scripts/check_final_preparation.py reuses PR141 full-config diff checker and gates
  approval, bound candidate SHA and semantics. --require-ready exits2 while pending.
- evaluation_plan.yaml records review2 declared SHA and existing run/api/grade/data
  tools, two independent draws, regression/heldout approval and Qwen deferral.
  No generation, grading, Gold recheck, previous full evaluation or replay was run.
- Next: read-only merge-tree probe of PR138, document conflict anchors and final
  execution procedure, verify preexisting file hashes, local commits only.

### Dependency and PR138 conflict-resolution preparation
| dependency | recorded SHA | integration status |
|---|---|---|
| latest main / merged PR136 | 0994ba7 | ancestor, existing implementation preserved |
| PR133 v3 data | d3d977c | ancestor, manifest/config lineage preserved |
| PR135 technologies | 043d766 | ancestor, existing reason/attach preserved |
| PR139 | cb1257f | ancestor, reused observation/diagnosis contracts |
| PR140 | 6f41d66 | ancestor, separate v17-derived candidate preserved |
| PR141 | d660859 | ancestor, swap checker/profiles reused |
| PR138 pending snapshot | 6913253 | virtual probe ONLY, not merged/approved |

- Read-only `git merge-tree --write-tree HEAD origin/final-pr138` succeeded with
  virtual tree 5556c251a36c1eca65827e29be28c42716ba2481. Its pipeline contains ALL:
  PR136 quantize forwarding, PR138 Selector, selection observation,
  observe_context generator flag and ObservedPipeline factory. No working file or
  Claude branch was changed. This is textual compatibility, not safety approval.
- Final SHA may differ. When approved, merge that EXACT SHA with --no-commit;
  inspect any conflict using base/ours/theirs function bodies. Never apply blanket
  --ours/--theirs. Preserve CrossEncoderReranker quantize keyword from main, selector
  init/coverage/dynamic-K/row quota from PR138, and our factory/observations.
- Relocate record_selection only if needed: after final selector decisions and before
  context text truncation; final generation observation stays after build_prompt and
  immediately before complete. Keep PR138 late-added sources in final delivery IDs.
- Common semantic adapter bridge: reviewed common parser must bind stable requirement
  IDs with model/attribute/value/conditions/unit/polarity/scope/witnesses into existing
  SemanticEvidence. Then reuse trace_evidence / diagnose / diagnose_boundaries.
  bind_subq_verifiers is a reserved registration point only; automatic common verifier
  invocation is NOT implemented before that contract is final. All current states
  remain UNKNOWN, and body-hash changes alone never prove compression loss.

### Ready gate and future execution procedure (NOT RUN)
1. Final PR138 SHA + safety approval, actual semantic bridge, approved final parent,
   and frozen candidate SHA must be recorded in integration_review. Until then
   `python scripts/check_final_preparation.py --require-ready` exits 2.
   The gate checks ancestor membership for approved PR138/candidate SHAs too.
2. Current check: all six dependency ancestors true, quantize forwarding true,
   BGE prompt profiles differ ONLY at generation.prompt_version, Qwen overlay
   differs ONLY at model/device/quantize/batch_size. All local data paths now exist.
   evaluation_ready remains FALSE for pending approval/semantic binding/candidate SHA.
3. Existing data integrity tool (only when artifacts change, not rerun here):
   `python -m exp_day5.verify_v3 --base-chunks <129 chunks> --base-index <129 index>
   --v3-chunks <D1 chunks> --v3-index <D1 index> --facts <facts>
   --config configs/final_preparation/bge_v16.yaml --tag d1`.
4. Future generation uses existing runner, same review2 declared hash and same set
   for both profiles; two independent draws in separate new output directories:
   `python -m brag.run --config configs/final_preparation/bge_v16.yaml
   --eval <approved review2 path> --out <new draw1-or-draw2 root>`;
   same command with bge_v17.yaml. No old results overwritten. Independent B executor
   uses the same frozen SHA/config/data/eval and per-question minimum aggregation.
5. Existing API conversion: `python -m exp_day5.api_replay --eval <same eval>
   --run <new run directory> --chunks <same D1 chunks> --config <same profile>
   --out <new output>`; include API Evidence and companion allowlist behavior.
6. Reuse existing grading/aggregation, no new evaluator: build the normal run index
   {started,n,config,run_dir,eval} from new run metadata only; then
   `python -m exp_day5.llm_grade_cli --index <new index> --pick <profile-prefix>
   --out <new grades> --cache <approved shared cache>` and
   `python -m exp_day5.suff_audit_cli --index <same index> --out <new aggregate>`.
   These commands may call grading APIs and are DEFERRED, not authorized/executed now.
   Keep the same grading version, Gold hash, failures, token/cost ledgers and P95.
7. Regression uses existing DEV30; held-out C requires approval before execution.
   Gold review2 declared SHA is recorded, not checked/regraded again this session.
8. Freeze BGE first. PR141 overlays now inherit this same BGE preparation parent;
   rebind it to approved final parent later. Qwen remains DEFERRED: unbound revisions
   and absent runtime revision pinning remain checker findings. No GPU/model loading.
9. Rollback: optimization.subq.enabled=false selects original RagPipeline, disables
   context observers; select v16/BGE config. No operational configuration was changed.

### Preservation, verification, resume
- Existing untracked files: all 33 hashes unchanged after merges and preparation.
  No broad git add, stash, reset, branch replacement or historical file overwrite.
- Shared git-info exclude ignored new subq source; only instrumentation.py was
  explicitly added with -f after verifying it is source, not a data artifact.
- New seam tests 7 PASS; new-file Ruff and commit hooks PASS. Prior whole-suite and
  120-record/Gold/full evaluations not repeated. GNU make remains unavailable.
- Local commits: d342aff(main), 62b0e9b(PR133), 2a71f7b(PR135), 5899c2e(PR139),
  6c160f5(PR140), c04ffc6(PR141), 2878876(preparation), 239c6c5(instrumentation).
- Final docs/gate commit follows; exact final HEAD: git rev-parse HEAD.
- Commits are LOCAL on requested integration branch; no remote PR update, main
  merge, server change or official submission. New generation/grading/embedding/
  model downloads = 0; incremental API cost $0.
- Resume only after final PR138 SHA: review diff from 6913253, integrate approved
  selector/matcher manually if needed, wire semantics, update final config parent,
  then run new seam checks justified by that code change. Do not redo old research.
