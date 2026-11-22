# gold_evidence ↔ 원본 PDF 자동 대조 도구 (M9, A 소유)

> 상태: **A 구현(독립 리뷰 지적 반영), B/C 검수 전.** 평가셋의 정답 근거(`gold_evidence`)가 실제 PDF 쪽과
> 이어지는지를 **후보 수준으로** 확인하는 로컬 도구다. **정답이 맞는지 판정하는 도구가 아니다.**
> 정답·key_facts·근거 쪽을 고치는 일은 이 결과만으로 하지 않고 `docs/EVAL_OPERATIONS.md` §5 의
> 절차(별도 PR + 원문 근거 + 검수자)를 따른다. 결과가 나쁘다고 평가셋을 고치지 않는다.

## 1. 한눈에 보기

| | |
|---|---|
| 무엇을 하나 | 평가셋의 `gold_evidence`(문서+PDF 쪽)가 가리키는 쪽에서 PDF 텍스트를 읽어, `key_facts` 의 문장·숫자·단위·모델명이 있는지 찾는다 |
| 무엇을 안 하나 | 정답 확정, 평가셋·PDF·청크 수정, 청크 검사(→ `scripts/verify_handoff.py`), LLM·임베딩 호출 |
| 쪽 번호 | **PDF 쪽(1부터)**. 인쇄된 쪽번호가 아니다 (manifest `printed_page_offset`) |
| 필요한 것 | `pymupdf` (`pip install -e ".[ingest]"`), 원본 PDF 2개(Git 에 없음) |
| 코드 | `src/brag/evaluate/evidence_check.py`(검사 로직), `scripts/check_evidence.py`(명령), `tests/test_evidence_check.py` |

`verify_handoff.py` 와의 차이: `verify_handoff.py` 는 **청크 파일**이 평가셋의 정답 쪽을 덮는지 본다.
이 도구는 청크를 쓰지 않고 **PDF 원문 텍스트**와 직접 대조한다. 둘은 서로 대체하지 않는다.
(PDF 의 SHA-256·크기 확인은 두 도구가 같은 일을 하지만, 이 도구는 결과를 구조화해 문항 판정에 쓰기 위해 따로 구현했다.)

## 2. 실행 (Windows PowerShell)

처음 한 번만:

```powershell
cd C:\dev\brag-main            # 본인 저장소 위치
pip install -e ".[dev,ingest]"
```

실행 (원본 PDF 폴더를 `--raw-dir` 로 알려 준다):

```powershell
$env:PYTHONUTF8 = "1"          # 한글이 깨질 때

# 1) 사람이 읽는 요약
python scripts/check_evidence.py --raw-dir C:\dev\brother-rag\data\raw

# 2) 문항별 사실(key_fact) 결과까지 자세히, 일부 문항만
python scripts/check_evidence.py --raw-dir C:\dev\brother-rag\data\raw --verbose --qid T-023 --qid T-026

# 3) JSON 결과를 "아직 없는 새 파일"에 저장 (폴더는 미리 있어야 하고, 기존 파일은 덮어쓰지 않는다)
python scripts/check_evidence.py --raw-dir C:\dev\brother-rag\data\raw --out "$env:TEMP\evidence_001.json"

# 4) JSON 을 화면에 출력
python scripts/check_evidence.py --raw-dir C:\dev\brother-rag\data\raw --format json
```

주의: PowerShell 5.1 의 `>` 리다이렉트는 UTF-16 파일을 만든다. JSON 을 파일로 받으려면 `>` 대신 `--out` 을 쓴다.

옵션: `--manifest`(기본 `data/manifest.json`), `--eval`(기본 `eval/dev_team.jsonl`), `--format text|json`,
`--out 새파일`, `--qid`(반복 가능), `--verbose`, `--strict`.

### 종료 코드

| 코드 | 뜻 |
|---|---|
| 0 | 검사 완료. MATCH·PARTIAL·NO_MATCH·UNVERIFIED 는 정보이며 실패가 아니다 |
| 1 | ERROR 가 있음: 문항의 근거 쪽 오류(없는 쪽, 없는 `document_id` 등) **또는 manifest 에 등록된 PDF 가 없거나 SHA-256·크기·쪽수가 다름(평가셋이 그 문서를 참조하지 않아도)**. `--strict` 이면 NO_MATCH 도 1 |
| 2 | 입력 오류 (파일 없음, 평가셋·manifest 형식 오류, 없는 qid, `--out` 경로 문제, pymupdf 미설치) |
| 3 | 내부 오류: 처리하지 못한 예외. 데이터 ERROR(1)와 구분된다 — 도구 결함이므로 알려 주세요 |

검사가 끝난 뒤 PDF 가 사라졌거나 읽을 수 없게 된 경우(`PDF_UNREADABLE_AFTER_CHECK`)는 입력 오류(2)가 아니라 데이터 ERROR(1)다.

### 출력 파일(`--out`) 안전 규칙

- 이미 있는 파일은 **덮어쓰지 않는다** (평가셋·manifest·PDF·청크·소스 포함 모든 기존 파일). 디렉터리를 지정하면 오류.
- 폴더를 자동으로 만들지 않는다. 원본 PDF 폴더(`--raw-dir`)에는 쓰지 않는다.
- **원자적으로 새 파일만 쓴다**: 임시 파일에 쓴 뒤 하드 링크(`os.link`)로 이름을 붙이므로, 검사 이후에 같은 이름의 파일이 생겨도
  `FileExistsError` 로 거부된다(덮어쓰지 않음). 쓰는 도중 실패해도 불완전한 결과 파일이 남지 않는다 (실패는 종료 코드 2 와 설명).
  하드 링크를 지원하지 않는 파일 시스템에서는 배타적 생성(`open(..., "x")`)으로 대신 쓰고, 실패하면 만든 파일을 지운다.
  (이 저장소의 Windows NTFS 에서 `os.link` 가 동작하고 기존 대상에 `FileExistsError` 를 내는 것을 확인했다.)
- JSON 에는 개인 PC 의 절대경로를 넣지 않는다 (파일·폴더 이름만). 결과 파일은 `runs/` 나 임시 폴더에 두고 커밋하지 않는다.

### JSON 결과 필드 (`schema_version` = 1)

필드 구성이 바뀌면 `schema_version` 을 올린다. 다른 도구는 이 값을 확인한 뒤 읽는다.

| 필드 | 내용 |
|---|---|
| `schema_version` | 정수. 현재 1 |
| `inputs` | `manifest`·`raw_dir`·`eval`(파일·폴더 **이름**만), `eval_sha256` |
| `documents[]` | `document_id`, `file_name`, `ok`, `reason`, `pdf_pages`, `manifest_pages`, `sha256_ok`, `size_ok` |
| `items[]` | `qid`, `category`, `answerable`, `status`, `reason`, `checked`, `facts_total`, `facts_matched`, `model_mapping_unchecked`, `pages[]`, `fact_best[]`, `answer_values` |
| `items[].pages[]` | `document_id`, `page`, `status`, `reason`, `text_chars`, `table_structure_suspected`, `facts_total`, `facts_matched`, `facts[]` |
| `items[].fact_best[]` | `{fact, status}` — key_facts 순서, **중복 문장도 하나씩**(`facts_total` 과 같은 기준) |
| `items[].pages[].facts[]` | `fact`, `status`, `kind`, `detail`, `found_values`, `missing_values`, `models_found`, `models_missing` |
| `errors[]` | 도구 수준 오류 (`PDF_CHANGED_DURING_CHECK`, `PDF_UNREADABLE_AFTER_CHECK`) |
| `summary` | `items`·`pages`(상태별 개수), `items_total`, `items_without_gold_evidence`, `items_model_mapping_unchecked`, `match_items_model_mapping_unchecked`, `documents_error`, `tool_errors` |
| `disclaimer` | 정답 판정이 아니라는 안내 문구 |

## 3. 결과 상태

| 상태 | 뜻 | 정답이 틀렸다는 뜻인가 |
|---|---|---|
| `MATCH` | 근거 쪽에서 key_fact **문장이** (공백·줄바꿈 차이와 각주 숫자를 빼고) 그대로 발견됨 | 아니다. 문장이 있다는 뜻이지 모델별 값이 맞다는 뜻이 아니다 |
| `PARTIAL` | 일부만 일치: 값(숫자·단위)이나 설명 문구 후보가 있으나 문장 단위로는 일치하지 않음 | 아니다 |
| `NO_MATCH` | 자동 텍스트 비교에서 못 찾음 | **아니다.** 표현이 달라서(예: 정답은 "클릭", 원문은 "클릭합니다"), 표·그림이라서 못 찾았을 수 있다. 사람이 원문을 본다 |
| `UNVERIFIED` | 판정할 수 없음: 텍스트가 없는 쪽, 모델 목록이 여러 개인 표(내용이 어느 모델의 것인지 모름), 모델명만 있고 내용이 확인되지 않음, 값은 있으나 설명이 확인되지 않음, 부정·한정 표현이 다름, 근거 없는 문항 | 아니다 |
| `ERROR` | 파일·처리 오류 (PDF 없음, SHA-256 불일치, 쪽 범위 밖, manifest 에 없는 `document_id` 등) | 근거 연결 자체가 깨진 것. 원인을 고친다 |

### 쪽 단위와 문항 단위는 다르다

- **쪽 판정**: 그 쪽에서 **모든** key_fact 가 MATCH 일 때만 MATCH. 일부만 일치하면 PARTIAL. 출력의 `(k/n)` 은 "그 쪽에서
  문장이 그대로 일치한 key_facts 수 / 검사한 key_facts 수"다. 예: `inkjet_ko p460=PARTIAL(1/2)`.
- **문항 판정**: key_fact 마다 **모든 근거 쪽 중 가장 좋은 결과**를 모아 정한다. 전부 MATCH 면 MATCH, 하나라도 MATCH·PARTIAL 이면
  PARTIAL, 그 외 UNVERIFIED 가 있으면 UNVERIFIED, 아니면 NO_MATCH. 근거가 여러 쪽에 나뉜 문항은 쪽마다는 PARTIAL 이어도
  문항은 MATCH 일 수 있다. `[사실 k/n 일치]` 가 문항 전체의 일치 수다.

### 모델별 값 대응은 확인하지 않는다

- 근거 쪽에 서로 다른 모델 목록이 둘 이상 있으면(사양표 등) 쪽 번호 뒤에 `*` 가 붙고, 문항에는 `model_mapping_unchecked: true` 와
  `MODEL_MAPPING_UNCHECKED` 사유가 붙는다. 요약에는 "모델 대응 미확인: N문항(그중 MATCH M문항)"이 나온다.
  이때 MATCH 는 **문장이 쪽에 있다**는 뜻이지 **그 값이 target_models 의 것**이라는 뜻이 아니다.
- **모델명 인식은 공용 `brag.models.extract_models` 가 한다**(AGENTS.md 규칙). 공백(`DCP T830DW`)·소문자(`dcp-t830dw`)
  표기도 같은 모델로 읽고, 대상 모델은 정식 코드로, 범위 밖 모델(예: HL-L2480DW)은 대상 모델과 섞이지 않는 별도 키로 다룬다.
  이 도구는 모델 코드를 찾는 정규식을 따로 갖지 않는다.
- 쪽의 "모델 목록(그룹)"을 세려면 모델이 **어느 줄**에 있는지 알아야 하는데 공용 함수는 위치를 돌려주지 않는다. 그래서 줄 단위로
  공용 함수를 불러(줄 끝이 `/` 라 다음 줄로 이어지는 목록은 한 줄로 이어서) 줄마다 나온 모델 키 집합을 한 그룹으로 센다. 한 줄에
  서로 다른 목록 두 개가 함께 나오면 한 그룹으로 세어 과소 집계될 수 있다(실제 두 PDF 의 1,099쪽에서는 이전 정규식 방식과 판정이
  모두 같았다). 위치를 돌려주는 함수가 필요하면 공용 모듈(`brag.models`) 변경이므로 별도 합의·PR 사안이다.
- key_fact 에 모델명이 있고 그 쪽에 모델 목록이 여러 개이면 내용이 일치해 보여도 `UNVERIFIED`(`table_model_association`)다.
- 모델명이 쪽에 **나온다는 것만으로는** 내용을 확인한 것이 아니다: 모델명 + 설명 문장은 설명이 확인될 때만 PARTIAL 이고,
  설명이 없으면 `UNVERIFIED`(`model_name_only`), 모델명만 있는 key_fact 는 `UNVERIFIED`(`models_only`)다.

## 4. 텍스트 비교 규칙 (보수적)

**문장 일치(MATCH)**: 유니코드 NFC, 눈에 보이지 않는 문자 제거, 공백·줄바꿈 제거(숫자와 숫자 사이 공백은 하나 남김)한 뒤 문장이
그대로 들어 있고, `4.1` 이 `14.1`·`4.15` 안에서 찾아지지 않게 숫자 경계를 확인한다. 글자 사이에 낀 1~2자리 숫자(각주 표시)는
`gapped` 로 표시한다(숫자 앞뒤에는 허용하지 않아 값이 바뀌지 않는다).

**그 밖의 경우**는 key_fact 를 모델명 / 값(숫자+단위) / 설명으로 나누어 확인한다.
- 값이 쪽에 없으면 NO_MATCH. 값은 있으나 설명이 확인되지 않으면 UNVERIFIED (값이 있다는 것만으로 근거를 확인한 것으로 보지 않는다).
- 설명은 **순서를 보는 비교**로 확인한다: 쪽 텍스트에서 순서대로 이어지는 3글자 이상 덩어리가 설명의 90% 이상을 덮어야 한다
  (`KEYWORD_COVERAGE_MIN`, `KEYWORD_MIN_BLOCK`). 문장 순서가 바뀌면 비율이 크게 떨어진다. 이 기준은 DEV 결과를 보고 정한 값이 아니다.
- 설명이 90% 이상이어도 **부정·예외·한정 표현**(않, 못, 없, 금지, 마십시오, 불가, 이상, 이하, 미만, 초과, 이내, 제외 등)의
  종류가 문장과 쪽의 해당 구간에서 다르면 `UNVERIFIED`(`negation_or_limit`)다. 문자열이 비슷하다는 것만으로 부정·예외의 뜻이 맞다고
  판단하지 않는다.
- 값 후보에서 한 글자 한국어 단위(매·개·장·회·번·분·초·줄·자)는 숫자에 바로 붙고 뒤에 이어지는 한글이 없거나 조사·어미일 때만
  단위로 읽는다 ("250 개요", "2 장치", "3번째" 는 단위가 아님).

하지 않는 것: NFKC 변환, 대시·곱셈 기호 통일, 대소문자 변환, 숫자 안·숫자 앞뒤에 글자 끼우기, 의미 비교.

## 5. 한계 (결과를 읽을 때 꼭 알아 둘 것)

1. **빠진 조건을 찾지 못한다.** 값과 설명이 쪽에 있으면 PARTIAL/MATCH 가 나온다. 대표 사례가 T-023(main 판본, PR #44 병합 전)이다:
   다용도 용지함 표의 "최대 80매"에 각주 3(Letter/A4 이상은 한 번에 1매)이 붙어 있는데 정답에는 이 예외가 없다. 도구는 "80매"를
   찾고 PARTIAL 로 보고할 뿐 각주가 빠졌다는 것은 알 수 없다. 이 오류는 사람이 원문(렌더링)으로 발견했다. 같은 종류(자동으로 못 찾는 것):
   ① 생략된 예외·조건·한정 표현, ② 표 각주의 적용 범위(값은 앞 쪽, 각주는 다음 쪽인 경우 포함), ③ 부정·반대 의미를 가진 문장 중
   문자열이 비슷한 것, ④ 값이 같은 쪽의 다른 항목에서 우연히 겹친 경우. 표·각주가 있는 문항은 반드시 사람이 PDF 쪽을 직접 본다.
2. **모델별 값의 대응을 확인하지 못한다.** 사양표처럼 한 쪽에 여러 모델 그룹이 있으면 값이 어느 모델의 것인지 텍스트만으로는 알 수 없다
   (위 `*`·`model_mapping_unchecked`). 설명과 값이 쪽의 같은 위치에 있는지(근접성)도 확인하지 않는다.
3. **표현이 다르면 NO_MATCH 가 나올 수 있다.** 정답이 원문을 줄여 쓴 문장(예: "…버튼 클릭"과 원문 "…버튼을 클릭합니다")은 보수적 기준 때문에
   NO_MATCH 가 될 수 있고, 이는 정답 오류가 아니다. 임계값을 낮춰 맞추지 않는다.
4. **표·그림·이미지 쪽, 쪽 경계를 넘는 표**는 텍스트 순서가 어긋나거나 비어 있을 수 있다 (예: 레이저 p622→p623, 잉크젯 p459→p460).
5. **PDF 텍스트층의 읽는 순서·문자(각주 숫자 등)에 의존한다.** 같은 PDF 로만 의미가 있다(SHA-256 로 확인).
6. `answerable=false`(근거 없음) 문항은 대조하지 않는다. 근거가 **없다**는 것은 자동으로 확인할 수 없다.
7. 이 도구의 통과가 정답의 정확성이나 B/C 독립 교차 검수의 완료를 뜻하지 않는다. `gold_answer` 의 값 후보는 JSON 의
   `answer_values` 에 참고용으로만 기록하고 판정에는 반영하지 않는다.
8. **설명 문구 비교(`ordered_coverage`)는 쪽 전체에 흩어진 조각을 같은 문장으로 볼 수 있다.** 순서는 보지만 일치 덩어리가 걸친
   거리에는 상한이 없어, 멀리 떨어진 조각들이 모여 기준(90%)을 넘길 수 있다(PR #47 리뷰에서 약 600자 간격 사례 확인). 이때도 결과는
   최대 PARTIAL 이고 `MATCH` 가 되지 않는다. 거리 상한은 모델 목록·각주가 끼어드는 실제 표 문장(수십 자)을 깨지 않는 값을 DEV 결과를
   보지 않고 정해야 해서 이번에는 하지 않았다(후속 과제).

## 6. 안전 장치

- PDF·평가셋·manifest 는 읽기만 한다. 끝난 뒤 PDF 의 SHA-256 을 다시 계산해 바뀌었으면 ERROR 로 알린다.
- 네트워크·LLM·임베딩 호출이 없다.
- 결과 JSON 에는 qid·key_facts·쪽 번호·판정 사유와 파일 이름이 들어가고 PDF 본문과 개인 PC 경로는 들어가지 않는다.
- 소스 코드에는 보이지 않는 문자(제로폭 등)를 직접 넣지 않고 코드 번호로만 적는다 (테스트가 확인).
