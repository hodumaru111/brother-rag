# PDF 문자 품질 진단

이 도구는 PDF/기존 Chunk를 읽고 검토 후보 보고서만 만든다. 데이터 수정·재생성·정규화·모델 태깅은 하지 않는다.
M7 작업 ID나 별도 완료 조건은 이번 조회에서 확인하지 못했다. 이 구현을 M7 완료로 표현하지 않는다.

## 기존 요구와 범위

BRIEF §3은 텍스트·표·각주 추출과 누락 점검을 요구한다.
기존 clean_text는 지정 ASCII 제어문자 제거와 앞뒤 공백 제거를 수행한다(PR #24).
DATA_HANDOFF §5와 Issue #37은 텍스트 품질 검사를 기존 인수인계 검증기의 사각지대로 기록한다.
H1(#43) 모델 태깅과 M9 수동 검수는 별도 작업이다. 스키마·평가셋·기존 configs·추출 코드를 변경하지 않는다.

## 실행

Python 3.12 및 기존 dev/ingest 의존성을 사용한다. 신규 의존성은 없다.
설정과 보고서는 이미 Git에서 무시되는 runs 아래 로컬 파일로 보관한다.
PowerShell 예시:

~~~powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONPATH = 'src'
New-Item -ItemType Directory -Force runs/text-quality/configs | Out-Null
@'
text_quality:
  min_page_characters: 40
  evidence_characters: 100
  unusual_script_min_characters: 4
  compare_page_omissions: true
'@ | Set-Content -Encoding utf8 runs/text-quality/configs/quality.yaml

python -B -m brag.ingest.quality --chunks C:/dev/brother-rag/data/processed/chunks.jsonl --manifest data/manifest.json --raw-dir C:/dev/brother-rag/data/raw --config runs/text-quality/configs/quality.yaml --output runs/text-quality/diagnostics.json
~~~

JSON은 입력 해시·정책·청크 수·발견 항목·분류별 집계를 포함한다.
CSV는 새 출력 경로와 --format csv를 지정한다. CSV는 발견 표만 저장하므로 재현성에는 JSON도 남긴다.
기존 출력/입력을 덮어쓰지 않는다. 종료 코드 0은 검사 완료, 2는 입력/설정/출력 실패다.
0이 결함 없음이라는 뜻은 아니다.
길이·개수 임계값은 필수 YAML 설정이다. 위 숫자는 제안 예시이며 팀 확정 기준이 아니다.
기존 B 소유 configs를 변경하지 않도록 runs/.../configs/*.yaml에 둔다.
분할된 v1 청크는 compare_page_omissions: false로 실행한다.

## 후보 유형

- replacement_character: U+FFFD.
- control_character: 탭/CR/LF 외 Unicode 제어문자.
- unusual_unicode: format/private-use/surrogate/unassigned 문자. 정상 용례도 가능하다.
- model_interrupted: 이상 문자 양쪽을 비교용으로만 이어 공유 extract_models의 인식 여부를 대조한다.
  별도 모델 추출기나 수정된 모델명을 저장하지 않는다.
- unusual_script_cluster: CJK Extension A/Yi 문자군 반복. 정상 다국어도 가능한 후보다.
- hangul_jamo_sequence: 연속 자모. 정상 자모/분해 한글도 사람이 검토한다.
- quantity_not_in_pdf_text: 같은 원문 추출에 없는 청크 숫자·단위.
- pdf_quantity_missing_from_chunk: 페이지 단위라고 선언한 입력에서 원문 쪽 숫자·단위 누락 후보.
- source_control_glyph: 원문 추출 제어 코드. 기존 정제가 숨긴 기호일 수 있어 렌더링 필요.
- low_source_text: 설정 길이보다 원문 텍스트가 적은 쪽. 링크·뒷표지는 정상일 수 있다.
- source_unavailable/source_page_unavailable/source_extraction_failed: 원문 대조 불가.

공백·줄바꿈만 다른 숫자/단위는 비교 키에서 무시한다. 원본 text는 보존한다.
전체 문장 교정·Unicode 정규화 치환·OCR·인터넷·LLM/임베딩 호출은 없다.
단위 종류는 패턴에 한정된다. 표 행 의미·모든 숫자·중복 개수·모든 글리프 손실을 검증하지 않는다.
청크와 PDF 추출이 같은 잘못된 글꼴 매핑을 공유하면 숫자 대조만으로 잡히지 않을 수 있다.
기존 schema/인수인계 검증도 별도로 실행한다.

## 판정과 사람 검수

SUSPECTED는 자동 검토 후보이며 오류 확정이 아니다.
UNVERIFIED는 원문 대조가 어렵다는 뜻이다. 짧은 페이지 자체를 오류로 부르지 않는다.
CONFIRMED는 검수자가 렌더링 등 원문과 실제 불일치를 확인했다는 명시적 기록이 필요하다.
자동 탐지로 CONFIRMED를 부여하지 않는다.

--reviews <검수.json>은 입력 해시와 finding_id에 묶인 명시적 검수 판정만 반영한다.
검수 JSON은 진단 JSON과 동일한 input_hashes, 다음 reviews 배열이 필요하다:

~~~json
{"input_hashes":{"<진단 JSON의 입력 경로>":"<동일한 SHA-256>"},
 "reviews":[{"finding_id":"<보고서 ID>","status":"CONFIRMED",
             "reviewer":"<원문 확인자>","note":"<페이지·위치·실제 불일치 설명>"}]}
~~~

새 출력 파일에 반영한다. 검수자/메모/ID/해시가 불일치하면 거부한다.
Finding은 로컬 진단 보고서이며 pipeline의 데이터 계약을 변경하지 않는다.
근거 문자열이 포함된 보고서·원문 캡처는 Git에 넣지 않는다.
문서와 테스트에는 공식 PDF/청크 본문을 붙여 넣지 않는다. 테스트는 합성 입력만 사용한다.

## Claude 수동 검수와 대조

기존 검수 파일을 수정하지 않는다. 후속 대조 키는 문서 ID·PDF 페이지·chunk_id·입력 해시다.
자동 미탐지/오탐지, 도형 안 한글, 버튼 기호, 소수점·단위, 표·각주 연결을 함께 확인한다.
원문에만 보이는 기호는 자동 검사에서 놓칠 수 있다. 낮은 텍스트 길이만으로 결함을 확정하지 않는다.
