# Competition MVP 빠른 시작 (A/B/C 팀원용)

## 가장 빠른 방법 (웹)
```powershell
git clone https://github.com/hodumaru111/brother-rag.git C:\dev\brag-a-evaluation-lab
cd C:\dev\brag-a-evaluation-lab
git checkout feat/A-continuous-evaluation-lab-#112
.\scripts\competition_mvp\Start-EvalLab.ps1
```
브라우저가 열리면 홈 → "새 모의고사 시작" → ① RAG 선택(GitHub PR/브랜치/main 카드) → ② 시험 선택 → ③ 환경 자동 점검 → ④ 시험 시작 → ⑤ 성적표. 끝나면 "내 성적표·오답노트 → 내보내기"로 결과 파일을 만들어 팀원과 공유하고 "성능 비교"에서 불러옵니다.
- 필요: `gh auth login`(GitHub 조회), 평가할 RAG 의 Python 환경과 청크·색인(팀 공유 경로의 파일, Git 에 없음), 리랭커 구성이면 모델 캐시와 torch. 자동 탐색이 못 찾은 것만 화면이 묻습니다. API 키는 저장하지 않습니다.
- 시험지: **기존 시험지 그대로 응시**(Smoke4, Day-4 Reasoning30, MIX-100 v2, V6 DEV112/Reason30, 승인 문항 종합), **원하는 영역으로 구성**(강의별 프로필 또는 유형·난이도·모델 필터 + Seed). 블라인드 3종(V6 Reason30B/MAX15/MAX15B)은 Git 에 없으며 원본 xlsx 로 로컬에서 가져옵니다(아래).
- 문제 은행 가져오기(로컬, 원본 수정 없음, 해시 검증):
  ```powershell
  .\.venv\Scripts\python.exe -B -X utf8 scripts\competition_mvp\import_banks.py   # Downloads 의 MIX-100 v2 md 2개 + v6_test_questions_1126.xlsx
  ```
  블라인드 3종은 `.cache\evaluation-lablind-banks\`(Git 제외)에만 생성됩니다. 해시가 다르면 등록하지 않고 멈춥니다.
- 평가 방식(② 단계에서 선택): **모드 5 전체 RAG 실전(유료, 기존 승인·한도)**, **모드 1 데이터 품질 검사(API 0회, 키 불필요)**, **모드 2 오프라인 검색 평가(외부 호출 0회 차단, 저장된 질문 임베딩 필요 — 없으면 자산 부족 표시)**, **모드 3 실제 검색 평가(질문 임베딩 API만, 답변 생성 없음, 승인 필요)**, **모드 4 기존 결과 재평가(성적표의 해당 탭, API 0회, 신규 시험 아님)**. 모드 1~3 은 답변 정확도·추론·토큰을 측정하지 않으며(미측정) 서로 점수를 섞지 않습니다. 모드 2·3 은 기존 `brag.retrieve.tune`(Hit@k, 정답 근거 coverage@k)을 재사용하므로 **로컬 리랭커 평가와 MRR/Recall@K 는 지원하지 않습니다**. 모드 1 은 이 작업에서 추가한 가벼운 점검(근거 페이지 청크 존재·대상 모델 태그)입니다.
- 아래부터는 웹을 쓰지 않고 터미널로 직접 하는 방법(고급)입니다.

---

내 PC에서 **내 RAG 구성**을 평가 대상으로 등록하고 승인된 Smoke4부터 실제 자체 평가를 돌리는 방법이다.
상태: MVP. 아래 "검증 상태" 표를 먼저 읽는다. 공식 점수가 아니라 **자체 진단용**이다. 공식 비공개 문항·응답은 이 저장소에 없다.

## 0. 검증 상태 (실제로 확인한 것만 "작동")
| 기능 | 상태 |
|---|---|
| Smoke4 동결·계획·Preflight·LOCAL 실행·리포트 | 작동 (v7_cr 구버전, XRR20K5MX 최신 제출 구성 각각 실제 4문항 실행) |
| 로컬 cross-encoder(BAAI/bge-reranker-v2-m3, CPU) | 작동 (XRR20K5MX 에서 `local_rerank_ok` 4/4) |
| 비용·호출 상한, 중단, 같은 run 재개 | 상한·예약 기록 작동. **UNCERTAIN 정산 명령은 없음**(막히면 새 run + 줄인 한도, 아래 오류 표) |
| 수치 사양 재채점 `rescore_numeric.py` | 작동 (수치 사양 4건 형식, 복합 추론에는 쓰지 말 것) |
| 자동 채점 `answer_proxy` | **문자열 일치 근사**. 표기가 다르면 0점이 나올 수 있음(`REVIEW_REQUIRED`). 정답률로 읽지 말 것 |
| 내 RAG 등록 | `make_target.py` 로 LOCAL 만 지원(저장소+config+Corpus+Index 필요). VM 대상은 **BLOCKED**(내부 호출량 보장 불가) |
| 문제 은행 | Smoke4 4 + Day-4 Reasoning30 + MIX-100 v2 100 + V6 DEV112/Reason30 + 블라인드 60(로컬 전용). 승인은 A(전예진)가 전달한 승인 기록이며 B/C 승인 이벤트는 만들지 않음(독립 증빙 수준은 `banks/BANK_CATALOG.json`) |
| 미검증 | 다른 PC 에서의 클린 설치 전체 재현, #125 R3-ADAPT-RR 등 실험 구성, Quick30/Reasoning 실제 실행, 문항 수 6~29개 동결(CLI 는 smoke 3~5 또는 정규 30/50/100 만) |

## 1. 저장소·브랜치
```powershell
git clone https://github.com/hodumaru111/brother-rag.git C:\dev\brag-a-evaluation-lab
git -C C:\dev\brag-a-evaluation-lab checkout feat/A-continuous-evaluation-lab-#112
```
(경로는 자유. 아래에서 `$R` 로 쓴다.)

## 2. 가상환경·의존성 (평가 프로그램용, Python 3.12)
```powershell
$R = 'C:\dev\brag-a-evaluation-lab'
cd $R
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -E -B -X utf8 scripts\competition_mvp\competition_cli.py --help
```
평가 **대상 RAG** 는 자기 저장소의 자기 가상환경에서 돈다(아래 3). 두 환경은 분리된다.

## 3. 내 RAG 구성 등록 (경로·SHA 하드코딩 없음)
필요: 내 RAG 저장소(깨끗한 git 상태, `src/brag`·`configs` 변경 없음), config YAML, 그 config 가 가리키는 `data.chunks`·`data.index_dir`(저장소 상대 경로에 배치), 사용할 Python.
```powershell
$RAG = 'C:\dev\my-rag'                      # 내 RAG 저장소
$RAGPY = "$RAG\.venv\Scripts\python.exe"
$CFG = "$RAG\configs\experiments\내_구성.yaml"
New-Item -ItemType Directory -Force "$R\.cache\evaluation-lab\mine" | Out-Null
& $RAGPY scripts\competition_mvp\make_target.py --label MYRAG --repo $RAG --python $RAGPY --config $CFG --out "$R\.cache\evaluation-lab\mine\target.yaml"
```
로컬 cross-encoder 를 쓰는 구성(예: XRR20K5MX)이고 내 RAG Python 에 torch/sentence-transformers 가 없으면 추가:
`--extra-site-packages <torch 가 설치된 site-packages> --hf-cache <BAAI/bge-reranker-v2-m3 가 있는 HF hub 캐시>`.
(외부 자산: 모델 가중치·Corpus·Index 는 Git 에 없다. 팀 공유 드라이브/기존 공유 경로를 쓴다. 청크 SHA 는 팀 공통 `8c7ddcba…`(2,727청크, sub400o3p_tf) 가 XRR20K5MX 기준.)

`target.yaml` 에서 **사람이 채우는 값**: `self_evaluation_approved: true`, `official_evaluation_inactive: true`(공식 평가 비실행 확인 후), `checked_at`, `valid_until`(타임존 포함 ISO), `prices.*.verified: true`.
단가는 공급자 검증 전이면 운영자 수용 추정치로 쓰고 근거 문구를 `verification_basis` 에 남긴다(공급자 검증이라고 쓰지 않는다).

## 4. API 키 (파일·채팅에 남기지 않는다)
`Run-CompetitionMVP.ps1` 이 SecureString 프롬프트로 받는다(메모리 안에서만, 끝나면 삭제). 키가 이미 `.env` 에 있으면 `-EnvFile <.env 경로>` 로 `OPENAI_API_KEY` 한 줄만 읽는다. `.env` 는 커밋하지 않는다.

## 5. 승인 문서 준비 (한 번만)
SELF 정책을 팀이 승인한다: `scripts\competition_mvp\configs\self-policy.DRAFT.json` 복사본에서 `review_status: APPROVED`, `approved_by`, `approved_at`, `approval_context: TEAM_ATTESTATION`, `unresolved_rules: []`, `policy_version` 을 채우고 지문을 갱신한다.
```powershell
$P = "$R\.cache\evaluation-lab\mine\self-policy.json"      # 수정한 정책 파일(.cache 아래 절대 경로)
# policy_fingerprint 갱신: 아래가 새 값을 출력한다 -> 파일의 policy_fingerprint 에 넣는다
.\.venv\Scripts\python.exe -E -B -X utf8 scripts\competition_mvp\Show-Subjects.py policy $P
.\.venv\Scripts\python.exe -E -B -X utf8 scripts\competition_mvp\competition_cli.py policy-register --file $P --registry "$R\.cache\evaluation-lab\mine\policy-registry"
```
source-observation: `configs\source-observation.EXAMPLE.json` 의 sha256 은 `competition_grade.py` 의 현재 해시와 같아야 한다 (`Get-FileHash src\brag\evaluate\lab\competition_grade.py`), policy_id·policy_version 도 맞춘다.

## 6. 무료 Preflight 와 Smoke4 (승인된 4문항)
모든 출력 경로는 **절대 경로이고 `.cache\evaluation-lab` 아래**여야 한다.
```powershell
$B = "$R\scripts\competition_mvp\banks"; $W = "$R\.cache\evaluation-lab\mine"
$CLI = "$R\scripts\competition_mvp\competition_cli.py"; $PY = "$R\.venv\Scripts\python.exe"
& $PY -E -B -X utf8 $CLI competition-prepare --bank "$B\SMOKE4_APPROVED_BANK.json" --gold-review "$B\SMOKE4_GOLD_REVIEW.json" --authority "$B\GOLD_AUTHORITY.json" --questions 4 --smoke --out "$W\smoke4-exam.json"
Copy-Item "$R\scripts\competition_mvp\configs\limits.smoke4.yaml" "$W\limits.yaml"
& $PY -E -B -X utf8 $CLI competition-plan --exam "$W\smoke4-exam.json" --bank "$B\SMOKE4_APPROVED_BANK.json" --gold-review "$B\SMOKE4_GOLD_REVIEW.json" --authority "$B\GOLD_AUTHORITY.json" --target "$W\target.yaml" --registry "$W\policy-registry" --policy-id self-diagnostic-proxy --policy-version approved-1 --observation "$W\source-observation.json" --limits-config "$W\limits.yaml" --repeats 1 --out "$W\smoke4-plan.json"
```
출력의 `subject_fingerprint` 를 `execution-approval.TEMPLATE.json` 복사본(`$W\approval.json`)에 넣고 승인자·시각·만료·한도(LLM 40, 임베딩 72, $0.65 이내)를 **본인이 직접** 채운다 (`provider_limits_confirmed: true`).
```powershell
& $PY -E -B -X utf8 $CLI competition-preflight --plan "$W\smoke4-plan.json" --approval "$W\approval.json" --out "$W\preflight.json"
```
`credentials_present` 와 일반 `real_adapter_and_runtime_guard` 만 BLOCKED 이면 정상(키는 실행 때 주입, 실행 장치는 7번이 보호). 이슈 #112 에 한 줄 기록(목적·대상·한도)한 뒤 실행한다(CONTRIBUTING: 비용 있는 평가는 기록 후).

## 7. 실제 평가 실행
```powershell
& "$R\scripts\competition_mvp\Run-CompetitionMVP.ps1" -Plan "$W\smoke4-plan.json" -Approval "$W\approval.json" -Run "$W\smoke4-run-01" -ApprovePaid
```
중단: `competition-stop --run "$W\smoke4-run-01"`, 재개: 같은 명령에 `-Resume -ClearStop`.

## 8~9. 다른 문제 은행·Gold 검수·동결
- 은행 후보 확인(무료): `competition-candidates --bank <은행.json>`. Reasoning 후보: `banks\DAY4_REASONING_30_CANDIDATE_BANK.json`, 검수표 `banks\DAY4_REASONING_30_REVIEW_SHEET.md`, 기존 승인 증빙 `banks\GOLD_APPROVAL_REUSE_MAP.json`.
- Gold 는 **작성자와 다른 실제 검수자의 승인 기록**이 있어야 동결된다(`gold-authority` / `gold-review` 형식은 `configs\*.TEMPLATE.json`, `banks\SMOKE4_GOLD_REVIEW.json` 참고). 승인 대리 작성·시각 지어내기 금지.
- 승인된 문항 수에 따라 `--smoke`(3~5) 또는 `--questions 30/50/100` 으로 `competition-prepare`. 은행이 바뀌면 `bank_fingerprint` 가 바뀌어 검수 기록을 다시 묶어야 한다(`Show-Subjects.py bank <파일>`).

## 10~12. 결과·리포트·제출
```powershell
& $PY -E -B -X utf8 $CLI competition-report --plan "$W\smoke4-plan.json" --run "$W\smoke4-run-01" --out "$W\smoke4-report-01"
& $PY -I -X utf8 "$R\scripts\competition_mvp\rescore_numeric.py" "$W\smoke4-run-01" --out "$W\smoke4-numeric-rescore.json"   # 수치 사양 문항만, run 폴더는 읽기 전용
```
팀 공통 비교 제출: 이슈 #112 에 대상 ID(저장소 SHA·config)·문항 은행 fingerprint·정책 버전·문항수·토큰/호출/비용·`local_rerank_ok`(해당 시)·자동 채점과 의미상 정답 구분을 표로 남긴다. API 키·비공개 경로·원본 PDF/청크/색인/가중치는 올리지 않는다.

## 웹 UI (Streamlit, 로컬 셀프서비스) - 3~12단계를 화면으로
```powershell
cd $R
.\.venv\Scripts\python.exe -m pip install -r scripts\competition_mvp\ui\requirements-ui.txt
.\.venv\Scripts\streamlit run scripts\competition_mvp\ui\app.py --server.address 127.0.0.1
```
메뉴: 홈 / 새 모의고사 / 내 성적표·오답노트 / 성능 비교 / 문제 은행 / 환경 및 고급 설정. 홈의 "새 모의고사 시작" → ① RAG 선택(추천·병합 완료·개발 중·최신 main·등록된 구성, 담당자 필터·검색, 문서/테스트/평가 도구 PR 은 기본 숨김) → ② 시험 선택(기존 시험지 또는 프로필·크기·난이도로 새로 만들기, Gold 상태·출제 가능 수 표시) → ③ 환경 자동 점검(RAG Python·청크·색인·리랭커·API 키를 이 PC 에서 찾고 여러 개일 때만 선택 요청) → ④ 시험 시작(한도 요약·승인 확인란·키) → ⑤ 성적표. PR 을 고르면 그 PR 이 바꾼 config 만 후보로 보여 주고(관계 근거가 없으면 임의로 연결하지 않음), 추천은 근거가 있을 때만 표시한다. 전체 YAML 목록·경로·SHA 는 "고급"에 있다.
- GitHub 는 `gh` CLI(`gh auth login`)로 읽기 전용 조회(main·PR·브랜치, 10분 캐시 + 새로고침). 병합 PR 은 병합 커밋을 고정, 열린 PR/브랜치는 가져온 SHA 를 고정하고 `.cache\evaluation-lab\ui\worktrees\<sha>` 격리 worktree 에서만 사용한다(기존 작업 폴더·main 불변).
- 코드를 내려받기 전에 변경 파일과 분류(RAG 후보/문서·테스트만)를 보여주고 동의를 받는다. 누락된 청크/색인은 자동 성공 처리하지 않고 경로를 표시하며, 이미 있는 다른 로컬 checkout 에서 복사만 지원한다(다운로드 없음).
- 승인·공식 평가 비실행·단가 수용 확인란과 API 키 입력은 사용자가 직접 한다. 키는 저장하지 않고 실행 프로세스 환경에만 전달한다.
- 결과는 `.cache\evaluation-lab\ui\` 아래 로컬 저장. 내보내기(`*.eval-lab-result.json`)를 다른 팀원 파일과 가져와 비교한다: 시험지·Gold·정책·반복·완료 여부가 다르면 비교 차단, 코퍼스/색인이 다르면 '참고용' 체크 시에만 허용.
- 강의별 평가 프로필(Phase 2 기존 엔진 재사용, `scripts/competition_mvp/configs/exam-profiles.yaml`): balanced / baseline(1~3강) / scale(4~6강) / structure(7~9강) / workflow(10~12강) / integration(13~15강) / custom 을 모의고사 구성에서 역할과 무관하게 선택하고 `profile-preview` 배분을 본다. 정규 30/50/100문항 동결에 프로필이 적용되며(smoke 는 미적용) 승인 문항이 배분을 못 채우면 막힌다. 성적표·비교에서 유형/난이도별 성능을 보여 준다. 프로필의 강의-유형 상관은 `UNVERIFIED_USER_HYPOTHESIS`(공식 출제 비율 아님). custom 값 덮어쓰기는 미리보기만, 문항별 강의(1~15강) 태그 성적은 미제공.
- **미구현/미지원**: 중앙 서버·실시간 DB 동기화, 출제 Seed, 직접 비율 편집, 이전 오답 재시험(새 은행 Gold 재검수 필요), 6~29문항 정규 동결, VM 대상, **#125 AF Ultimate**(자체 harness `af_ultimate.live` 가 `RagPipeline` 을 monkeypatch 하는 방식이라 현재 Adapter(`build_pipeline(config)`)로는 R3-ADAPT-RR 이 적용되지 않음 - 별도 어댑터 필요).
- **검증 범위**: Streamlit AppTest 로 전 메뉴 렌더, 서버 기동(health 200), GitHub 조회, 병합 커밋 worktree, config 해석, 자산 점검·복사, 내보내기·비교(V7CR vs XRR20K5MX)를 실제로 확인했다. 브라우저 클릭과 UI 의 유료 실행 버튼 경로는 이 PC 에서 아직 확인하지 않았다(엔진 경로는 CLI 로 검증).

## 자주 나는 오류
| 증상 | 해결 |
|---|---|
| `absolute_cache_path_required` / `trace_output_must_be_lab_cache` | `--out` 을 `<레포>\.cache\evaluation-lab\…` 아래 절대 경로로 |
| `FileExistsError` | 같은 경로 파일이 있음. 새 이름으로(기존 run·결과는 덮어쓰지 않는다) |
| `target_rag_source_or_config_dirty` | RAG 저장소 `src/brag`·`configs` 변경 커밋 또는 되돌린 뒤 `make_target.py` 다시 |
| `target_code_sha_changed` / `loaded_config_changed` | 대상 저장소 SHA·config 가 바뀜. `make_target.py` 다시 실행 → plan·approval 새로 |
| `unverified_model_price_or_cap` | `prices.*.verified: true` 와 토큰 상한 필요(운영자 수용 추정치 사유 기록) |
| `approval_invalid_or_expired` | approval 의 subject_fingerprint·한도·만료 확인(plan 과 한도 동일해야 함) |
| `unconfirmed_previous_request_reconciliation_required` | 같은 run 은 재개 불가. 새 run 디렉터리 + 미확정 예약을 뺀 줄인 한도의 새 plan·approval |
| `rewrite` 호출이 즉시 실패 | 키/모델 접근 확인. 무료 점검: `GET /v1/models/gpt-6-luna` (과금 없음) |
| 로컬 리랭커 로딩 실패 | `--hf-cache` 가 HF hub 구조(`models--BAAI--…`)인지, `--extra-site-packages` 에 torch 가 있는지 |
| 한글이 깨짐 | 모든 명령에 `-X utf8` |
