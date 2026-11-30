# Continuous RAG Evaluation Lab — Phase 1 (Core Evaluation Engine, 하드닝 반영)

이슈 #112. **Mock 기반 지속 평가 엔진**입니다. 공식 평가·운영 파이프라인과 완전히 분리되어 있으며,
이 문서의 모든 점수는 **공식 Answer/Evidence Accuracy·Composite 와 무관한 Mock 점수**입니다.
합성 문항은 실제 Brother 제품 사양이 아닙니다. 8개 유형은 자체 분류이며 공식 평가 유형·출제 비율이 아닙니다.

## 범위
| 구분 | 내용 |
|---|---|
| 구현(Phase 1) | 설정·검증, 유형/난이도 배분, 합성 시험지·SHA-256, Mock 응답기, 결정론적 채점, SQLite 저장·중단·재개, Early Stop·Retry, 원자적 Export, CLI 진행 표시 |
| 차단(확장 인터페이스만) | `regression`, `weakness` 모드 — 실행 시 "미지원" 오류(종료 코드 2) |
| 미구현(후속) | 문항 생성(P2), 오류 원인 진단(P3), Brother/BM25 Adapter·A/B(P4), 웹 대시보드(P5), 지속 개선(P6), 범용 프레임워크(P7) |

기존 코드(`schemas.py`, `metrics.py`, 운영 코드, 평가 데이터)는 수정하지 않았습니다. 기존 `evaluate/` 모듈은 호출하지 않고
별도 패키지 `src/brag/evaluate/lab/` 에 둡니다(기존 지표는 공식 `EvalItem` 에 묶여 있어 합성 문항에 쓰지 않음). 실제 RAG Adapter 는 Phase 4 에서
`EvalItem`/`PipelineResult`/`RunRecord`/`Grade` 로 변환하는 층을 맡습니다.

## 실행
```powershell
$env:PYTHONPATH="src"
python -m brag.evaluate.lab.cli run --mode quick                       # 30문항
python -m brag.evaluate.lab.cli run --mode custom --questions 45 --difficulty mixed --repeat 3 --seed 42
python -m brag.evaluate.lab.cli run --mode quick --stop-after 7        # 7문항 후 안전 중단
python -m brag.evaluate.lab.cli resume --run-id <run_id>
python -m brag.evaluate.lab.cli status --run-id <run_id>               # 집계 + process_active + export 상태
python -m brag.evaluate.lab.cli export --run-id <run_id> [--verify]    # 재생성 / 완료 여부만 검증
```
`run` 옵션: `--mode {quick,standard,full,custom,regression,weakness}` `--questions N`(custom 만, 30~100)
`--difficulty {low,mid,high,mixed}` `--repeat {1,3,5,10}` `--seed N` `--adapter mock` `--run-id` `--reuse-exam`
`--token-budget N`(기록용) `--stop-after N` `--max-consecutive-errors N` `--max-retries {0,1}`
`--mock-{partial,wrong,false-refusal,unsupported,evidence-mismatch,review,transient-error,permanent-error,timeout} PCT`
(하나라도 주면 나머지 Mock 비율은 0).
`resume` 옵션: `--stop-after` `--max-consecutive-errors` `--approve-error-resume REASON` `--allow-code-change REASON` `--policy-reason REASON`.
**`--out-root` 는 없습니다**: 저장 위치는 현재 worktree 의 `runs/evaluation_lab/<run_id>` 로 고정입니다.
종료 코드: 0 정상, 1 기타(`export --verify` 불완전 포함), 2 설정 오류·미지원, 3 무결성/코드 변경 차단, 4 잠금, 5 시스템 오류, 6 재개 정책, 130 중단.
중단: Ctrl+C 또는 run 폴더에 `STOP` 파일. `stop-after` 는 호출 단위 조건입니다.

## 저장 위치 보호 (D-01, D-10)
- 모든 run 은 `runs/evaluation_lab/` 아래에만 생성됩니다. 별도 루트는 API(`base_dir=`, 테스트용)로만 줄 수 있고 같은 검사를 거칩니다.
- 문자열 접두어 비교가 아니라 정규화된 실제 경로 + reparse point(symlink/junction) 검사. 거부 대상: `\\?\`·`\\.\`·UNC, `..`, 상대 경로, 저장소 안의
  `runs/` 밖(eval/data/configs/src/docs/.git …), **다른 저장소·worktree**, Windows 시스템 디렉터리, 링크가 낀 경로.
- 검증 후에만 디렉터리를 만들고(`os.mkdir` 는 이미 있으면 실패하는 원자적 생성), 만든 직후 다시 검증합니다. 검증 자체는 아무것도 만들지 않습니다.
- run_id: 영문·숫자·`._-`, 1~64자, 점으로 끝날 수 없음, Windows 예약 장치명(CON PRN AUX NUL COM0-9 LPT0-9, 확장자·대소문자 변형 포함) 금지.
- **알려진 한계(TOCTOU)**: 검증과 생성 사이/이후에 같은 권한의 다른 프로세스가 경로 구성요소를 링크로 바꾸는 경쟁은 완전히 막을 수 없습니다.

## 설정 (D-04)
문항 수 30~100(기본 30), 반복 1/3/5/10. 내부 설정 객체는 **엄격한 타입 계약**: `bool`·`float`(3.0, NaN, inf)·문자열 enum 은 거부합니다
(`repeat=True`, `repeat=3.0`, `mode="quick"` 등). CLI 문자열은 argparse 가 명시적으로 파싱합니다. 저장된 설정 복원도 알 수 없는 키·타입을 거부합니다.
30/50/100 은 표 그대로, 그 외는 보간 + 최대잔여법(동률은 앞선 항목 우선, Fraction 기반 독립 기준 테스트로 고정).

## 시험지·데이터 누출 (D-06)
- generator **synthetic-2**: 질문은 passage 들(`[SYN-DOC-xx#pN] …`)과 질문으로 구성. 식별자는 근거 passage + 방해 passage 모두에 붙는 **공개 라벨**이며
  "출처 = 정답 근거" 표시가 없습니다. 어느 passage 가 근거인지(`gold_evidence`)·기대 정답·핵심 사실은 Gold 에만 있습니다.
- 정답 근거를 틀리게 인용하면 채점이 탐지합니다: 근거 집합이 gold 와 **정확히 같을 때만** `evidence_ok`(부족·초과·다른 passage = `evidence_mismatch`, 답 정오와 별도).
- Gold 의 key_facts 는 생성기 변수로 직접 만들고, Mock 응답기는 생성기·채점기·Gold 를 import 하지 않는 독립 파서를 씁니다(AST 테스트).
- **한계**: 가장 쉬운 난이도에는 passage 가 하나라 근거가 자명하고, 정답값은 passage 에 적힌 값을 조회하는 폐쇄형 문제이므로 풀이 입력의 공개는 불가피합니다.
  이것은 **함수 인자 수준 분리**이며 프로세스 수준 데이터 격리가 아닙니다. 실제 문서 의미 기반 채점도 구현하지 않았습니다.
- 버전: 생성기/채점기/Adapter 버전을 run 메타와 manifest 에 기록. 이전 버전(v1) run 은 소급 수정하지 않으며 이 코드로 열 수 없습니다(`legacy_schema`).

### Adapter 입력 계약 (adapter-input-2, NF-1)
- 응답 Adapter 는 `PublicQuestion(qid, question, round_index)` **만** 받습니다(`slots` dataclass). **category·difficulty·answerable·기대 정답·key_facts·gold_evidence·채점 기준/결과·이전 회차 기록은 전달하지 않습니다.**
  category·difficulty 는 시험지 관리·채점·집계용(`exam_items`, `exam.jsonl`)으로만 유지됩니다. `qid` 는 유형을 담지 않는 순번(`Q001…`)이며 답변 불가 문항의 위치는 시드마다 섞입니다.
- 이전 계약에서는 category 로 답변 불가(`no_evidence`)를 알아내 선택적으로 거부하는 어댑터가 3/3 만점을 받을 수 있었습니다. 지금은 category 를 읽을 수 없습니다. (항상 거부하는 어댑터가 정상 거부 점수를 얻는 것은 결함이 아닙니다.)
- **한계**: 함수 인자 수준의 분리이며, 같은 프로세스의 악의적 코드가 저장소·DB·파일을 직접 여는 것은 막지 못합니다(프로세스 수준 격리 아님). 문제 풀이에 필요한 입력(passage 의 값)과 별도 채점용 정보의 노출은 구분합니다.
- 합성 문항은 엔진·저장·채점 계약을 검증하는 fixture 입니다. 실제 Brother RAG 의 의미 기반 정확도를 측정한다고 주장하지 않으며, 공식 문서 기반 출제·방해 근거·모델 범위 검증은 Phase 2 입니다.

## 채점
CORRECT/PARTIAL/WRONG/REVIEW_REQUIRED/ERROR/TIMEOUT + 오류 유형. 최종답은 `최종답:` 표지 값만 정규화 비교, 핵심 사실은 `설명:` 토큰 일치.
표지 없음·최종답 복수·**설명의 부정 표현(`아님` 등)** → REVIEW_REQUIRED. 정상 거부=CORRECT, 부당 거부=WRONG, 근거 없는 답변=WRONG.
집계의 분모는 **항상 계획 문항 수**(오류·타임아웃·미실행 제외 없음). strict(`mock_accuracy_over_planned`)와 부분점수 0.5(`mock_weighted_over_planned`) 구분.
`missing_response` 는 어휘로만 예약(발생 경로 없음).

## 오류 격리 (D-02)
- Adapter 응답은 채점 전에 계약 검증(`validate_response`): 타입(answer str, refused bool, citations list[str])·토큰/호출 수(음수·bool·NaN 거부)·지연 값,
  **Mock 이 실제 사용량을 보고하면 거부**(실제·Mock 사용량 혼합 금지). 위반 = 해당 문항 ERROR(`invalid_response`).
- Adapter 의 예기치 못한 일반 예외·채점 예외 = 해당 문항 ERROR(`unexpected_error`/`grading_error`), run 은 계속. **저장하는 것은 고정 코드/예외 클래스명뿐**이며
  예외 메시지는 기록하지 않습니다(비밀 노출 방지). 이미 기록된 문항은 성공으로 덮어쓰지 않습니다.
- `KeyboardInterrupt`/`SystemExit` 는 잡지 않습니다(KeyboardInterrupt 는 안전 종료 기록 후 재전파).
- SQLite/디스크 오류(`sqlite3.Error`, `OSError`)는 문항 오류가 아니라 **시스템 오류**: 상태 `aborted_system_error` 로 안전 중단(종료 코드 5).

## 저장·재개·정책
- `state.sqlite`(WAL, FULL sync, FOREIGN KEY·CHECK 제약, schema v2)가 원본. 문항당 1 트랜잭션(시도·응답·채점·**문항 digest**).
- **run 생성 경합(D-08)**: 디렉터리를 원자적으로 만들고 곧바로 run 잠금을 잡은 채 초기화·실행. 같은 run_id 동시 생성은 한쪽만 성공하고 다른 쪽은 깨끗한 설정 오류(종료 코드 2). 초기화 실패 시 방금 만든 디렉터리만 정리.
  재개는 검증과 실행을 하나의 잠금 안에서 수행.
- **재개 정책(D-03)**: 연속 오류로 자동 중단(`stopped_errors`)된 run 은 `--approve-error-resume REASON` 없이는 재개되지 않습니다(종료 코드 6). 승인 시 이전 상태·사유·승인 사유·카운터 초기화 값을
  `events` 에 기록합니다. 중단 정책(`max_consecutive_errors`)은 run 에 저장되어 재개에도 승계되고, 바꾸려면 `--policy-reason` 이 필요하며 변경 전·후가 기록됩니다.
  수동 중단(`interrupted`/`stopped_early`)은 기존처럼 재개되며 연속 오류 카운터는 DB 의 말미 연속 실패 수로 이어집니다.
- 재시도: 일시 오류만 최대 1회, 영구 오류·오답 재시도 안 함, 타임아웃은 기본 재시도 안 함. 모든 시도(실패 포함)는 `attempts` 에 영구 보존.

- **legacy(schema v1) run (NF-3)**: `status`/`resume`/`export` 는 작업별 메시지("legacy run 의 상태 조회/재개/Export 를 지원하지 않습니다 … 원본 산출물은 변경되지 않았습니다")와 종료 코드 3 으로 차단됩니다.
  판별은 읽기 전용·immutable 로 `schema_version` 만 확인하며 잠금 파일·`-wal`/`-shm` 을 포함해 **어떤 파일도 만들거나 바꾸지 않습니다**(테스트: 원본 i1 복사본 해시 불변). 마이그레이션은 구현하지 않았습니다. 유료 평가 도입 전에 별도 버전 호환 정책이 필요합니다.
- 계약 버전: Lab `0.3.0-phase1-final-fixes`, `adapter-input-2`, 생성기 `synthetic-2`, 채점기 `grader-2`, Adapter `mock-3`, 스키마 v2, Export `export-2`. 하나라도 run 시작 시점과 다르면 재개를 차단합니다.

## 무결성·재현성 (D-07)
재개 전 검증: 설정·시험지·정답 해시(DB 와 `exam.jsonl`/`gold.jsonl`, 줄바꿈 CRLF/LF 차이는 변조로 보지 않음), 생성기/채점기 버전, `PRAGMA integrity_check`·`foreign_key_check`,
논리 정합성(응답↔채점↔시도 일치, 실패 문항에 응답 없음, 중복·초과 없음, 상태와 처리 수 일치), **문항별 digest 재계산**. 불일치는 고정 코드와 함께 재개 차단(종료 코드 3).
커밋 직후 강제 종료로 생기는 checkpoint 지연은 변조가 아니며 SQLite 기준으로 복구·기록합니다.
manifest: 전체 Git SHA, tracked/untracked dirty 경로 수, **Lab 소스 파일별 SHA-256·전체 코드 fingerprint**, Lab/생성기/채점기/Adapter 버전, 배치 ID, 라운드별 실제 seed·시험지 해시, 결과 digest.
**코드 fingerprint 가 run 시작 시점과 다르면 재개를 차단**합니다. 의도한 변경은 `--allow-code-change REASON` 으로만 허용되며 코드 이력(`code_history`)·`mixed_code_versions`·보고서 경고로 남습니다.
**한계**: SHA-256/digest 는 우발적 손상과 부분 변조 탐지용입니다. 같은 저장소의 데이터·해시·digest 를 함께 고칠 수 있는 공격자는 막지 못하며 외부 신뢰 기준(서명·원격 보관)이 필요합니다.
git SHA 가 base 와 같고 dirty 인 미커밋 상태의 재현성은 코드 fingerprint 로만 확인됩니다.

## 산출물과 원자적 Export (D-09)
`runs/evaluation_lab/<run_id>/`(git 제외): `exam.jsonl gold.jsonl responses.jsonl grades.jsonl wrong_answers.csv partial_answers.csv review_required.csv error_analysis.json token_usage.csv run_manifest.json report.md`
(+ 실행 중 상태 `checkpoint.json`, 원본 `state.sqlite`, `export_manifest.json`, `run.lock`, `export.lock`).
- 한 번의 읽기 스냅샷으로 모든 데이터를 읽고 → `export_manifest.json` 을 `in_progress` 로 게시 → 임시 폴더에 전체 생성(파일별 sha256·레코드 수) → 파일 게시 → `complete` manifest 게시.
- 여러 파일 전체의 원자성은 보장되지 않으므로 **완료 기준은 `export_manifest.json`(state=complete) + 파일 해시 일치**입니다. `status`/`export --verify` 는 `complete | stale | in_progress | corrupt | missing` 를 판별합니다.
  게시 도중 강제 종료는 `in_progress` 로 남고 다음 export 가 임시물을 정리하며 재생성합니다. 동시 export 는 `export.lock` 으로 직렬화, 실행 중 export 는 허용(스냅샷).
- `status` 의 `process_active` 로 강제 종료된 run 과 실행 중 run 을 구분합니다.
- 실제 사용량(`real_usage`)과 합성 추정(`synthetic_usage`)은 다른 필드. Mock 은 실제 호출·토큰이 항상 0.

### Export 소비 계약 (NF-2, `export-2`)
소비자는 개별 파일을 직접 열지 말고 `read_verified_export(out, require_current=False)` 를 사용합니다. 검증에 쓴 **바이트를 그대로** 반환하며(`VerifiedExport.files`), 다음을 모두 확인합니다:
`export_manifest.json` 완료 상태·계약 버전·**자체 해시**·run_id, 필수 파일 목록, 파일별 sha256·레코드 수, `run_manifest.json` 의 결과 digest(다른 세대 혼합 차단), 최신 DB 와의 비교(`current|stale`).
상태: `missing / in_progress / corrupt(파일·사유) / stale / changed`(읽는 도중 새 세대 게시 → 짧게 재시도). 게시 쪽은 Windows 공유 위반을 재시도합니다.
**한계**: 이 함수를 쓰지 않고 파일을 직접 여는 외부 프로그램은 통제할 수 없고, 반환 이후 디스크 파일이 바뀌는 것은 소비자 책임입니다. 개별 파일에 generation 필드를 넣지 않았습니다. 후속 소비자(대시보드·A/B·독립 2회 집계 등)는 이 reader 만 사용해야 합니다.

## 네트워크 (D-12)
테스트 fixture 는 `socket.connect/connect_ex/send/sendall/sendto/create_connection/getaddrinfo/gethostbyname*` 호출을 **감지해 실패**시킵니다(실제 연결 없음).
이 fixture 는 `lab_helpers` 를 import 한 Lab 테스트 모듈에만 적용됩니다. Python 수준 감지일 뿐 C 확장·subprocess·OS 전체의 네트워크 격리가 아닙니다.
Lab 소스에는 네트워크·LLM 클라이언트 import 가 없음을 AST 테스트가 확인합니다.

## 시험지 공급자 확장 설계 (구현 아님)
현재 결합: `engine._load → build_exam`(합성 전용), `make_adapter`/`SUPPORTED_ADAPTERS`(Mock 고정), `LabConfig.mock`(해시에 포함), 채점기의 `최종답:/설명:` 응답 형식, 저장 스키마의 합성 gold 필드.
Phase 2 전에 합의할 인터페이스(제안):
```python
class ExamProvider(Protocol):        # Synthetic / Fixed / Document-based / Regression / Weakness
    name: str; version: str
    def build(self, cfg, round_index) -> tuple[list[ExamItem], list[GoldItem]]: ...
class ResponseNormalizer(Protocol):  # Adapter 원응답 → AdapterResponse(계약 검증 통과)
class Grader(Protocol):              # (GoldItem, AdapterResponse) → Grade
```
- 엔진·저장·Export·재개는 이미 공급자와 무관합니다(ExamItem/GoldItem 계약만 사용). 바꿔야 할 곳: `LabConfig.exam_provider`(이름·버전·설정 해시), `Store` 의 gold 스키마(공급자별 확장 JSON),
  `engine._load`, `make_adapter` 레지스트리, 채점기 선택.
- Regression/Weakness 는 **과거 run 의 오답 기록**(원본 SQLite)에서 문항을 뽑는 공급자 — 이전 run 의 시험지·gold 해시 참조가 필요.
- Document-based 공급자는 유료 LLM·공식 문서가 필요하므로 별도 승인·예산·누출 검토 후(이번 범위 밖).

## 한계
- exactly-once: Mock 중복 방지(기본키)는 실제 외부 호출의 정확히 한 번 실행을 보장하지 않습니다. Phase 4 에서 호출 전 원장과 복구 정책이 필요합니다.
- 토큰 예산은 기록만(`enforced:false`). 강제 타임아웃·예산 집행은 Phase 4.
- 합성 채점 규칙이 실제 Brother 문서 답변 채점에 유효하다는 근거는 없습니다. 부정 표현 탐지는 키워드 기반입니다.
- Windows 외 OS 의 잠금(fcntl) 경로, OS 크래시·전원 차단의 fsync 내구성, 대화형 Ctrl+C 키 입력은 자동 테스트로 검증하지 않았습니다(Ctrl+C 는 CTRL_C_EVENT 신호 전달로 검증).
- `missing_response`(D-15)는 현재 어디서도 생성되지 않는 **예약 어휘**입니다(탐지 기능이 아님). 미실행(`not_run`)·강제 종료(`running`+`process_active=False`)·어댑터 오류(ERROR/TIMEOUT)·행 손상(재개 차단)은 구분되며, 실제 외부 응답 누락은 Phase 4 의 호출 원장과 함께 구현합니다.

## 공식 평가 정책 대응 (설계 단계, 미구현)
2026-11-25 12:24:49 공지(12:27 이후 접수분)의 근거 점수 분모 확대·독립 2회 평가·재현성·캐시 보정은 **Phase 1 에 구현되어 있지 않습니다.** 이 Lab 의 점수는 공식 점수가 아닌 Mock 점수입니다.
설계(정책 레지스트리, Paired Evaluation, 정책별 점수 계층, 토큰·캐시 보정, 미확정 항목)는 `.cache/evaluation-lab/final-fixes/` 의 설계 문서에 있으며 공용 정책 문서 변경은 별도 PR 로 제안합니다.
