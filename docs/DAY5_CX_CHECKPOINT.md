# DAY5 CX 결합 체크포인트 (보류 중 — 재개 가능)

점수는 내부 대리 점수(자기 채점)·소표본이며 공식 점수가 아니다.

## 기준과 저장 위치
- 기준: #143 `d77b3c782eb793893be91446eac06df7ec652216` (브랜치 `exp/A-day5-final-integration`, **변경하지 않음**, B 독립 평가용).
- CX 결합 브랜치: `exp/A-day5-final-cx` (worktree `C:\dev\brag-a-day5-final-integration` 에서 분기). 체크포인트 SHA 는 이 브랜치 최종 커밋(`git rev-parse exp/A-day5-final-cx`). 첫 커밋 `731615e` 는 #143 평가 점수 표기 정정(문서만, 별도 개선 브랜치에도 재사용).
- 원격 push: `origin/exp/A-day5-final-cx` (force push·reset·clean 없음).

## 구현한 CX 기능 (기본 꺼짐, #143 기본 동작 불변)
| 항목 | 위치 | 비고 |
|---|---|---|
| 부분 답변 유지 `generation.keep_partial_answer` | `src/brag/generate/generator.py` (`is_not_found_only(answer, keep_partial)`, `generate_answer(keep_partial=)`), `pipeline.py` | **#142 의 판정식·옵션 이름 그대로 이식**(코드 직접 재사용이 아니라 같은 로직을 #143 generator 에 복사: #143 의 `observe_context`·`prompt_options` 인자를 보존하려면 파일 통째 덮어쓰기가 불가). 순수 거부 문장은 옵션이 켜져도 거부 유지(시험) |
| 근거 순서 `optimization.context_order: first_last` | `pipeline.py` (`order_first_last`) | 1등 근거 맨 앞·2등 맨 뒤. **#142 와 다른 적용 위치**: 최종 근거 선택·Dynamic Top-K 압축 뒤, 결정론 힌트 번호 계산 전(힌트의 `[n]` 이 실제 전달 순서와 일치, ObservedPipeline 관측 스냅샷·ESG attach 는 청크 ID 기준이라 보존). 검색 순위·응답 retrieved 순서 불변 |
| 프롬프트 `v16_cx` | `src/brag/generate/prompts/v16_cx.md` | v16 + CX 지침 5줄 중 **v16 과 겹치지 않는 정책만**(규칙 3: 부분 답변 우선·현재 장비 상태·실측 시간 거부 예외, 규칙 7: 같은 표 행 관련 값·제품 코드 동반·절차 단계 빠짐없이·실패 시 다음 조치). 탈락 사유·근거 번호 지침은 v16 규칙 2·6·7 과 중복이라 제거. +384자 |
| 설정 | `configs/final_preparation/bge_v16_cx.yaml` | bge_v16 상속 + 위 3가지 |
| 평가 하네스 | `exp_day5/final_live.py` | 구성 cx/kp/fl/cxall, `--arms`, `--screen-sets`, `--phase compare`(기준선 #143 기록과 같은 문항 비교) |
| 시험 | `tests/test_cx_options.py` (4개) | 기본 동작·정상 거부 불변·순서 함수·프롬프트 계약. 전체 977 passed / 11 skipped, ruff 통과 |

#142 와의 충돌: #142 는 main 기준 `generator.py`/`pipeline.py` 를 수정한다. 같은 로직을 이식했으므로 #142 를 나중에 병합하면 두 파일에서 텍스트 충돌이 나지만 의미는 동일하다(해결: #143 쪽 `observe_context`·`prompt_options`·selector·reasoner 를 유지하고 #142 의 두 옵션 읽기만 남김). #142 의 v13_cx 프롬프트·config 는 v13 기반이라 사용하지 않았다.

## 소표본 실측 (기준선 = #143 기록 r1·r2 의 같은 문항, 각 구성 1회)
| 구성 | MAX30 12문항 A/E/Comp/tok | DEV30 6문항 Comp | C 4문항 Comp |
|---|---|---|---|
| #143 기준선 | .941/.856/91.5/3,679 | 73.7 | 100.0 |
| cx(프롬프트만) | .941/.879/92.2/3,699 | 73.7 | 100.0 |
| kp(부분 답변 유지만) | .872/.894/87.8/3,718 | 71.7 | 88.3 |
| fl(순서만) | .941/.894/92.7/3,767 (P95 18.6s) | 76.7 | 100.0 |
| cxall(결합) | .948/.848/91.8/3,621 | 71.7 | 96.2 |
- 해석: 모두 노이즈 범위. kp 단독은 Answer 가 내려갔고(C −11.7) 결합에서도 이득이 없었다. 순서(fl)는 Evidence 소폭 상승이지만 P95 상승 1회. **유망 후보 없음 → MAX30 2회 전체 평가는 하지 않았다(B 가 V16CX·CX 를 동일 채점기로 비교 중이므로 CX 단독·V16CX 단독도 반복하지 않음).**
- API(CX 소표본 88문항): 생성 $0.040 + 재작성 $0.005 + 채점 $0.006, 질의 임베딩은 캐시 적중(신규 0).

## 보존된 상태
- 완료된 생성·채점 결과: `.cache/final/cx/<arm>/<set>/r1/{records,trace}.jsonl`, `api/records.jsonl`, `compare_summary.json`, `judge_calls.jsonl`, 채점 캐시 `grade_cache_*.jsonl`. #143 평가: `.cache/final/full/`, `.cache/final/screen/`, 질의 벡터 `.cache/integration/query_vectors/`(573개). 모두 `.gitignore` 로 로컬 보존(키·.env·PDF·청크·색인·비공개 자료는 커밋하지 않음).
- 실행 중이던 평가 프로세스: 없음(전부 완료). 중단된 실험 없음.

## 재개 명령 (PowerShell; 환경은 `.cache/final/env_final.ps1`)
```powershell
. .cache\final\env_final.ps1; Set-Location C:\dev\brag-a-day5-final-integration
git switch exp/A-day5-final-cx
# 결합 후보 소표본 재실행(체크포인트 재개: 완료 문항은 건너뜀)
& $PY -m exp_day5.final_live --phase screen --arms cxall --screen-sets max30:12,dev30:6,c:4 --out .cache/final/cx
& $PY -m exp_day5.final_live --phase compare --arms cxall --out .cache/final/cx --base .cache/final/full
# 유망하면 MAX30 2회 전체: bge_v16_cx 구성은 final_live 의 arm 'cxall'
```
미완료: cxall 의 MAX30 2회 전체·DEV30/C 전체 평가, 결합 후보 SHA 확정, `bge_v16_cx.yaml` 승인 게이트.
