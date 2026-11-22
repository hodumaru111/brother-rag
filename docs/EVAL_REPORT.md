# 오프라인 평가 리포트 (`brag.evaluate.report --out`, A 소유)

> 저장된 평가 실행 결과를 읽어 **기존 내부 지표**와 문항별 오류를 정리한다. 새 지표를 만들지 않고 `metrics.py`·`schemas.py`는
> 바꾸지 않는다. 이 리포트의 수치는 **팀 내부 지표이며 대회 공식 점수·순위(Composite 등)가 아니다**
> (`docs/EVALUATION_GUIDE.md` §1.1). API 를 호출하지 않는다.

## 1. 입력 (기존 계약 그대로)

| 파일 | 모델 | 설명 |
|---|---|---|
| 평가셋 JSONL | `EvalItem` | `eval/dev_team.jsonl` 등 |
| 실행 기록 JSONL | `RunRecord` | `make run` 이 만드는 `runs/<run_id>/records.jsonl` |
| 채점 JSONL (선택) | `Grade` | 사람이 채점한 `grades.jsonl`. 없으면 Answer Accuracy 는 미확정 |

## 2. 실행

```powershell
$env:PYTHONUTF8 = "1"
python -m brag.evaluate.report --eval eval/dev_team.jsonl `
    --records runs/<run_id>/records.jsonl --grades runs/<run_id>/grades.jsonl `
    --out runs/<run_id>/report
```

- `--run runs/<run_id>` 를 주면 `--records` 대신 그 폴더의 `records.jsonl` 을 읽는다. `--k`(기본 5)는 Hit@k 의 k.
- `--out` 이 **없으면 기존 동작**(`make score`: 표 한 줄 출력 + `metrics.json` 저장)이 그대로다.
- `--out` 은 **아직 없는 폴더(상위 폴더는 있어야 함) 또는 빈 폴더**만 쓴다. 파일·비어 있지 않은 폴더·없는 상위 폴더는 거부하고
  아무것도 쓰지 않는다. 쓰기 직전 다시 검사하고 파일은 배타적으로 생성해 기존 파일을 덮어쓰지 않는다. 실패 시 직접 만든 파일만 정리한다.
- 예시의 `runs/`는 실제 .gitignore 제외 경로다. `reports/`는 제외되지 않으므로 안전한 기본 예시로 쓰지 않는다.
  결과를 Git에 올리지 않으며, 다른 경로를 선택한다면 git check-ignore로 제외 여부를 확인한다.
- 종료 코드: `0` 성공(경고가 있어도), `2` 입력·출력 경로 문제(이유를 출력하고 점수를 계산하지 않음).
  내부 오류(쓰기 중 실패 등)는 예외로 종료 코드 `1`이다.

## 3. 출력

| 파일 | 내용 |
|---|---|
| `report.md` | 요약. 맨 위 경고(기록 누락·미채점) → 입력 SHA-256 → 내부 핵심 지표 → 보조 지표 → 유형별 → 정답형/근거 없음 → 확인 필요 문항 → 해석 주의 |
| `items.csv` | 문항별 한 줄: 상태·결과 구분·채점 여부·점수·찾은 gold 쪽·지연·토큰·비용·오류 단계·`flags`(`ungraded`, `false_refusal`, `unsupported_answer`, `error`, `timeout`, `missing`, `hit_miss`, `estimated_usage`, `timeout_usage_unknown`) |
| `summary.json` | 기계 판독용. `metrics`(= `compute_metrics()` 반환값 전체), `by_category`, `by_answerable`, `auxiliary`, `lists`, `integrity`, 입력 **파일 이름·SHA-256·바이트** |

CSV·JSON 에는 질문·정답·답변 본문과 개인 PC 경로를 넣지 않는다.
**튜터(Runner) 비공개 문항 로그에는 사용하지 않는다.** 공개·팀 DEV 실행 기록 분석용이다.

### 추정 토큰·비용과 타임아웃
tokens.n_estimated_calls가 1 이상이면 Markdown의 토큰·비용 옆에 추정치 포함 경고를 표시한다.
가짜 백엔드 등 추정값이 섞인 합계를 실측 합계로 보지 않으며, **비용 0은 무료 호출을 뜻하지 않는다.**
타임아웃은 토큰 사용량·비용을 알 수 없어 0으로 기록될 수 있다. 이 0은 실제 사용량 0의 증거가 아니다.
이미 남은 LLMCall은 그대로 합산하고 지표·분모·토큰·비용 수치를 보정하거나 추정해서 채우지 않는다.
CSV에는 estimated_usage, 호출 기록 없는 타임아웃에는 timeout_usage_unknown 플래그를 남긴다.
JSON의 기존 tokens.n_estimated_calls와 n_timeout은 그대로 유지한다. USD 표시는 소수 6자리다.

## 4. 지표 정의의 출처와 분모

모든 점수는 `src/brag/evaluate/metrics.py` 의 `compute_metrics()` 가 계산한다(원본). 유형별·정답형/근거 없음 집계는 평가셋 항목을 나눠
같은 함수를 다시 호출한 값이다.

### Hit@k 해석 범위
Markdown의 Hit@k·완전 Hit@k·gold 쪽 찾은 정도와 CSV의 gold_pages_found/hit_miss는
모두 final_hits(rec)가 선택한 **최종 검색 결과 기준**이다. 기본 k=5라면 최종 결과의 Hit@5다.
선택 우선순위는 기록된 단계 중 Rerank → Hybrid → Vector → BM25다.
우선순위가 높은 단계의 목록이 비어 있어도 그 단계가 있으면 선택하며 하위 단계로 보충하지 않는다.
따라서 이 보조 분석을 Vector·BM25·Hybrid·Rerank 단계별 성능 비교로 해석하지 않는다.
단계별 비교는 **B의 검색 실험 로그에서 별도로 확인**한다.
JSON의 metrics.hit@k_by_stage는 compute_metrics()가 이미 반환하는 값을 그대로 보존한 것이며,
이 PR에서 단계별 계산·비교 기능을 추가하거나 집계값·분모를 변경한 것은 아니다.

- Answer Accuracy: 분모는 (해당 집단의) 전체 문항. 오류·타임아웃·기록 누락은 0점, 정답형 거부는 0점, 근거 없음 문항은 거부해야 1점.
- Evidence Accuracy: 채점된 `ANSWERED` 정답형만. Hit@k: 정답형 전체. 거부 관련 지표: `metrics.py` 의 정의 그대로.
- **내부 핵심 지표**: Answer·Evidence Accuracy, Hit@k, 거부 관련 4개. **보조 지표**: 성공률, 오류·타임아웃·누락, 지연, 토큰, 비용,
  완전 Hit@k(gold 쪽 2개 이상 문항 중 모두 찾은 비율)와 gold 쪽 찾은 정도의 분포(`docs/EVALUATION_GUIDE.md` §6 의 보조 지표).
  `예외·각주 반영률`은 구현하지 않았다(검수자 `note` 해석 필요).

## 5. 입력 무결성과 미채점 해석

| 상황 | 동작 |
|---|---|
| qid 중복(평가셋·기록·채점), 평가셋에 없는 qid, run_id 불일치·혼합, 잘못된 JSONL·스키마, 빈 파일 | **점수를 계산하지 않고** 이유를 출력, 종료 코드 2 |
| 실행 기록 누락(평가셋에는 있는데 기록 없음) | `metrics.py` 규칙대로 0점·실패로 계산하되 리포트 맨 위에 **경고**, `summary.json` 의 `integrity.status = INCOMPLETE` |
| 미채점(정답형이 답했는데 `Grade` 없음) | `answer_accuracy` 는 **미확정**(`None`). `answer_accuracy_partial` 은 참고용으로만 표시. `n_ungraded`·`ungraded_qids` 보존 |
| 점수에 쓰이지 않는 채점(정답형이 아니거나 답하지 않은 문항) | `integrity.grades_unused` 에 나열(경고) |

실행 기록이 비어 있으면 수치를 만들지 않는다.

## 6. 재현 방법과 실제 API 평가와의 차이

- 같은 세 입력 파일이면 같은 결과다(SHA-256 으로 확인). 이 리포트는 **이미 저장된** 실행 결과를 읽을 뿐이며 검색·생성을 다시 하지 않는다.
- 실제 API 평가(`make run`)는 비용·횟수 제한이 있고 B 검색기·C 생성기 통합이 선행된다. 이 도구는 그 결과의 분석만 담당한다.
- 이 저장소에는 아직 실제 평가 실행 결과가 없다. 테스트는 합성 데이터로만 한다.

## 7. 한계

- 내부 지표와 대회 공식 점수의 대응(분모·거부 처리)은 확인되지 않았다(`docs/EVALUATION_GUIDE.md` §1.1). 리포트의 수치를 공식 점수로 옮겨 쓰지 않는다.
- Answer Accuracy 의 채점은 사람이 한 `grades.jsonl` 에 의존한다. 채점의 정확성은 이 도구가 검증하지 않는다.
- `summary.json`의 기존 단계별 지표 필드와 이 리포트의 최종 결과 보조 분석은 구분한다. 단계별 비교·해석은 B 실험 로그에서 확인한다.
- 실행 간 비교표, 그래프, 오류 원인 자동 분류(검색 실패 vs 생성 실패)는 하지 않는다.
