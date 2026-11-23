# 평가 실행 전후 비교 — Issue #54

main의 RunRecord·Grade·EvalItem과 compute_metrics()를 사용하는 오프라인 비교 도구다.
main 에 병합된 단일 실행 리포트(`report.py`, `run_report.py`, PR #53)와 독립적이며 해당 코드를 복사·수정·의존하지 않는다(같은 `compute_metrics()` 와 입력 스키마만 쓴다).
기존 평가셋·스키마·지표·검색·생성 코드는 변경하지 않는다. 새 의존성이나 API 호출은 없다.

## 사용법
개발 환경 설치 후 PowerShell:
```powershell
$env:PYTHONPATH = 'src'
python -m brag.evaluate.compare_runs --eval eval/dev_team.jsonl `
  --before runs/<before_id> --after runs/<after_id> --out runs/<new_comparison>
```
각 실행 폴더의 records.jsonl은 필수이고 grades.jsonl, meta.json, config.yaml은 선택적이다.
grades는 실행 폴더에서 자동 로드한다. 실제 채점하지 않은 문항에 Grade를 만들어 넣지 않는다.
출력 부모 폴더는 미리 존재해야 하고 출력 폴더 자체는 없어야 한다. 기존 빈 폴더도 거부한다. 기존 출력 경로와 충돌하면 `output must be a new directory: <경로>`로 해당 경로를 표시한다.
입력 실행 폴더·평가셋/스냅샷 폴더 내부 출력과 심볼릭 링크를 통한 덮어쓰기를 거부한다.
오류는 종료 코드 2, 정상 리포트 생성은 0이다. 비교 차단 상태 리포트도 생성 성공이면 0이다.
출력 경로 충돌 오류는 원인을 구분해 알린다. 출력 상위 폴더가 없으면 `output parent directory does not exist: <경로>`,
입력 폴더·평가셋 폴더 등 보호 경로와 겹치면 `output overlaps protected input path: <충돌한 보호 경로>`를 출력한다(보호 정책은 그대로다).

### 종료 코드 0의 의미 (자동화 주의)
- 입력 자체가 유효하면 평가셋 불일치(MISMATCH)나 동일성 미확인(UNKNOWN)이어도 보고서를 만들고 종료 코드 0을 반환할 수 있다.
- **종료 코드 0은 두 실행이 비교 가능하다는 뜻이 아니다.** 보고서를 생성했다는 뜻일 뿐이다.
- 자동화(CI·스크립트)는 반드시 `comparison.json`의 `dataset_comparable` 값을 확인해야 한다. `false`이면 점수 변화 비교로 쓰지 않는다.
- 입력 형식 오류, 경로 충돌, 출력 위치 오류 등은 기존대로 종료 코드 2이며 출력물을 만들지 않는다.

## 평가셋 동일성
모든 입력은 기존 Pydantic 모델로 검증하고 SHA-256을 기록한다.
각 실행의 평가셋 해시가 --eval의 바이트 해시와 일치해야 직접 점수 비교를 허용한다.
다음 중 한 가지로 실행별 근거를 제공한다.
- 실행 당시 meta.json에 별도로 기록한 eval_sha256.
- --before-eval / --after-eval로 사용자가 실행 당시 사용본이라고 확인한 스냅샷 파일.

현재 main 러너는 eval 경로만 저장하고 eval_sha256이나 스냅샷은 자동 저장하지 않는다.
이 도구는 러너를 수정하거나 현재 eval 파일을 과거 스냅샷으로 간주하지 않는다.
실제 과거본이 보관되어 있고 연결 관계를 확인한 경우에만 다음처럼 지정한다.
```powershell
python -m brag.evaluate.compare_runs --eval eval/dev_team.jsonl `
  --before runs/<before_id> --after runs/<after_id> --out runs/<new_comparison> `
  --before-eval <before_historical_snapshot.jsonl> --after-eval <after_historical_snapshot.jsonl>
```
사용자 지정 스냅샷과 실행의 연결 관계 자체는 자동 증명하지 못한다. 현재 파일을 복사하거나
meta를 사후 수정하여 동일성 증거를 만들지 않는다. meta와 스냅샷이 상충해도 차단한다.
MATCH / MISMATCH / UNKNOWN을 구분하며, 불일치·확인 불가이면 상태 비교만 남기고
집계 지표·점수·Hit@5 및 증감은 차단한다. 줄바꿈만 달라도 해시는 다르며 임의 정규화하지 않는다.
미등록 qid·중복 qid·혼합 run_id·혼합 git/config 버전·잘못된 JSONL은 실패한다. 빈 `records.jsonl`(파일은 있으나 내용 없음)은 중단된 실행으로 보고 실패한다(단일 실행 리포트와 같은 규칙, 종료 코드 2). 전 문항이 '기록 누락=악화'로 분류되는 것을 막기 위해서다. 단일 실행 리포트는 빈 `grades.jsonl` 도 거부하지만, 이 도구는 파일이 없거나 비어 있는 `grades.jsonl` 을 미채점(→ 비교 불가)으로 취급한다.
기록 누락은 입력 오류로 제거하지 않고 missing으로 남겨 기존 분모를 유지한다.

## 비교 결과
- comparison.md: 6개 절 — ① 비교 대상 실행(run_id·기록 수·해시·평가셋 동일성) ② 문항 분류(전체/비교 가능/개선·악화·변화 없음·비교 불가,
  비교 불가 사유, 상태 전이, 악화·개선 문항 표, 검색과 답변 방향이 엇갈린 문항) ③ 내부 지표 표(증감 = after − before)
  ④ 오류·누락·미채점 현황 ⑤ 메타데이터 유무·실험 조건(SAME/DIFFERENT/UNKNOWN) ⑥ 해석의 한계.
- item_deltas.csv: qid·유형·before/after 상태·정상/부당 거부 구분(outcome)·지연 초과·Hit@5·Answer·Evidence 점수와 각 delta·방향(up/down/same/n/a),
  지연·토큰·비용의 before/after/delta, `usage_caveat`(추정 토큰 `estimated_usage`, 호출 기록 없는 타임아웃 `timeout_usage_unknown`), 분류와 사유.
- comparison.json: compute_metrics() 원값, 집계 증감, 문항별 변화, `n_items`·`n_comparable`·`incomparable_reasons`·`status_transitions`·`worsened_qids`,
  입력 해시·조건·메타데이터 유무·한계.
질문·gold·실제 답변·청크 본문·전체 설정은 출력하지 않는다. CSV 수식 접두어는 이스케이프한다.
지연·토큰·비용은 낮을수록 좋아 정확도와 방향이 반대이므로 **분류에 쓰지 않고** 관측값만 기록한다. 평가셋 동일성이 확인되지 않으면 이 값들도 비운다.
delta는 after - before다. Answer Accuracy는 미채점이 있으면 None이며 partial은 참고값이다.
Evidence Accuracy 원값은 기존 코드 그대로다(Grade.evidence_score=None을 0으로 집계하는 경우 포함).
별도 evidence_grading_complete와 문항별 미확정 표시를 제공하고 미완료이면 근거 점수 증감을 숨긴다.
None/CSV 빈칸은 미확정·해당 없음·비교 불가이며 임의의 0점이 아니다.

문항 분류는 새 종합 점수가 아닌, 기존 점수·Hit@5의 방향을 정리한 보조 분석이다.
- IMPROVED / WORSENED: 비교 가능한 값이 한 방향으로만 변화.
- UNCHANGED: 비교 가능한 값이 동일. 답변 문구까지 동일하다는 뜻은 아니다.
- INCOMPARABLE: 평가셋 불명/불일치, 미채점, 방향 상충, 실패한 기준 실행 등.
comparison.md 2절은 분류 외에 **진단용 Hit@5 개선·악화 문항** 목록(qid만)을 비교 결과에서 자동 계산해 보여 준다.
평가셋 동일성이 확인된 경우에만 출력하고, 기록 누락·실행 실패 문항과 Hit@5가 미확정인 문항은 제외한다.
미채점 문항도 이 목록에는 나타날 수 있으나, 위 분류(개선/악화 판정)는 바꾸지 않는다. 품질 개선 판정이 아니라 검색 변화 관찰용이다.
정상 실행에서 오류/누락/타임아웃/기존 지표 기준 기한 초과로 바뀌면 실행 악화로 분류한다.
실패한 기준 실행의 회복은 상태에 기록하지만 품질 개선으로 확정하지 않는다.
미채점이면 Hit@5 변화가 있어도 전체 문항 분류는 비교 불가다. 개별 Hit 변화는 별도로 볼 수 있다.
P95는 완료 기록만, 토큰·비용은 모든 호출·재시도를 포함하는 기존 정의다.
빠른 오류나 누락으로 비용·지연이 낮아진 것을 성능 개선으로 해석하지 않는다.

## 실험 조건과 한계
config.yaml 바이트 해시, 기록된 git SHA, LLMCall의 관찰 모델 목록을 비교한다.
meta의 선택적 chunks_sha256·prompt_sha256도 읽지만 현재 러너가 저장한다고 가정하지 않는다.
이 선택적 메타데이터는 비교 도구의 읽기 규약이며 공용 스키마 변경이나 팀 합의 완료가 아니다.
값이 없으면 UNKNOWN, 값이 다르면 DIFFERENT다. 동일 모델 목록도 호출 순서/횟수까지 같다는 뜻은 아니다.
기록된 필드가 같아도 모든 실행 조건을 증명하지 못하므로 same_conditions_verified는 false다.
같은 평가셋에서 조건이 달라도 관찰된 증감은 표시하되 특정 변경의 인과 효과를 주장하지 않는다.
모든 지표는 팀 내부 지표이며 공식 대회 점수·순위나 공식 Composite가 아니다.

## 기존 평가 도구와의 관계
`report.py`(`make score`)와 `report --out` 의 단일 실행 리포트(`run_report.py`, PR #53 병합됨)는 한 실행을 요약한다. 이 도구는 두 실행의 저장된 결과를 비교만 하며, 지표 정의는 `metrics.py` 의 `compute_metrics()` 를 그대로 호출한다(재정의 없음). 실행·채점·검색·생성을 다시 하지 않는다.

## 검증
tests/test_compare_runs.py는 합성 데이터만 사용한다. 실제 LLM 평가 결과는 사용하지 않았다.
전체 pytest, Ruff, 금지 파일, JSONL 및 diff 검사를 실행한다.
로컬 runs/compare-synthetic/의 예시는 합성 입력·보고서이며 Git에 포함하지 않는다.
공용 tests 영향과 비교 불가 정책·평가셋 연결 규약은 향후 B/C 리뷰가 필요하다.
