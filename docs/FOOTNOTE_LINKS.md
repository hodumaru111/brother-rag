# 표·각주 쪽 간 연결 sidecar (`data/footnote_links.jsonl`)

상태: **A 오프라인 후보** — 검색·색인·운영에 연결돼 있지 않다. 청크 본문·`chunk_id`·임베딩·색인은 바뀌지 않는다.
메타데이터만 만든 상태이므로 **검색 성능 개선을 입증하지 않는다**(검증은 "원문과 연결이 맞는가"이지 "검색이 좋아졌는가"가 아니다).

## 왜 필요한가
매뉴얼은 PDF 1쪽 = 청크 1개다. 사양표 값은 앞 쪽에, 그 값의 조건(각주)이나 표의 제목·나머지 행은 다음 쪽에 있으면 청크에서 연결이 끊긴다.
예) 잉크젯 p459 `최대 용지 용량 ³ 최대 80매`의 각주 3(`한 번에 Letter/A4 크기 이상인 용지 1매만…`)은 p460, 레이저 p625 `팩스 사양` 표 제목·`MFC 모델` 조건·`주소록 … 200 위치` 행과 p626 `바로 가기 … 10 위치` 행.

## 파일 구성 (스키마 v2)
- `data/footnote_links.jsonl`: 한 줄에 연결 하나(`schema_version: 2`).
- `data/footnote_links.meta.json`: 파일 단위 기준값 — `chunks_sha256`(실제 청크 파일 전체 SHA-256), `chunk_count`, `links_sha256`(LF 통일 기준, Windows CRLF 체크아웃에 영향받지 않음), `link_count`, `schema_version`. **청크 SHA 가 다르면 검증기·로더가 거부한다**(`index_meta.chunks_sha256` 와 같은 방식, 별도 파일이라 기존 JSONL 소비 구조는 그대로).

| 필드 | 의미 |
|---|---|
| `link_id` | 결정적 ID(`문서:p원표->p각주:fn번호:해시`) |
| `document_id`, `relation_type` | 문서. `footnote_body`(번호가 있는 각주 본문이 뒤 쪽에 있음) / `table_continuation`(표 제목·조건·앞 행은 앞 쪽, 이어지는 행은 뒤 쪽) |
| `direction` | `forward`(source 가 들어오면 target 구간을 붙임) / `bidirectional`(source·target 어느 쪽이 들어와도 반대편 구간을 붙임). **`footnote_body` 는 항상 forward, `table_continuation` 은 항상 bidirectional**(검증기가 강제) |
| `source_chunk_id`, `source_page` | 표(마커)가 있는 청크 |
| `target_chunk_id`, `target_page` | 각주 본문(또는 연속 행)이 있는 청크, 1~3쪽 뒤 |
| `footnote_marker` | 각주 번호(`table_continuation` 은 null) |
| `source_anchor`, `target_anchor` | 청크 본문에서 **정확히 1번** 나타나는 8~90자 원문 구절(구간 시작 위치). 서로 다른 표의 같은 번호를 구분하는 유일한 수단 |
| `target_end_anchor` | 구간 끝을 정하는 원문 구절(다음 각주 번호가 없는 마지막 각주·표 연속 행에 필수, 있으면 그 직전까지). 임의 글자 수로 자르지 않는다 |
| `target_body_sha256`, `target_span_chars` | target 구간(각주 본문 전체 또는 표 연속 행)의 지문·길이. 원문 텍스트는 저장하지 않는다 |
| `footnote_models`, `body_parts` | target 구간에 실제로 있는 모델명(확장 없음). 각주가 모델 그룹별 문장으로 나뉘면 `body_parts`(그룹별 `models`·`sha256`·`chars`) |
| `source_span_sha256`, `source_span_chars`, `source_span_models` | `table_continuation` 의 source 구간(`source_anchor` ~ 쪽 끝, 쪽 번호 제외) 지문·길이·모델 |
| `scope_note`, `review_notes`, `evidence` | 표 범위 설명, 검수 메모, 감사 근거·PDF SHA·`render_checked` |
| `status` | `VERIFIED`(원문 앵커·지문 + 원본 PDF 렌더 시각 대조) / `TEXT_VERIFIED`(렌더 대조 전) / `REVIEW_REQUIRED` |

### 구간 정의
- **footnote_body(forward)**: `target_anchor`(각주 번호로 시작) ~ (`target_end_anchor` 직전 | **다음 각주 번호 직전**). 문장·모델 그룹이 여러 개여도 자르지 않는다. 끝을 못 정하거나 400자를 넘으면 오류(조용히 일부만 자르지 않음). 이전 판은 첫 문장에서 잘라 `p459` 각주 2·3·`p463` 각주 6 의 뒷문장·다른 모델 그룹·`(팩스 기능이 있는 모델의 경우)` 조건이 빠졌다.
- **모델 그룹별 각주**(예: inkjet p459 각주 3 = `(DCP-T530DW/T535DW/T536DW) …` 문장 + `(DCP-T730DW/…/MFC-T935DW) …` 문장): 연결을 그룹별로 나누려면 문장·행 대응을 사람이 정해야 하고 그 대응은 PDF에 명시돼 있지 않다. 그래서 **본문 전체를 연결**(누락 없음, 추가 약 130자)하고 `body_parts` 로 그룹별 지문·모델을 제공한다. 검색 계층이 질문의 모델이 한 그룹에만 속하면 해당 부분만 붙이고(`body_parts[i].models`), 아니면 전체를 붙이는 방식을 쓸 수 있다.
- **table_continuation(bidirectional)**: source 구간 = `source_anchor` ~ source 청크 끝(쪽 번호 제외), target 구간 = `target_anchor` ~ `target_end_anchor` 직전. 두 구간 모두 800자·쪽 길이의 80%를 넘으면 거부(쪽 전체 추가 지양). 레이저 p625→626: source = `팩스 사양` 제목·`참고`·표 머리 행~`주소록 … 200 위치`(494자, p625 의 44%), target = `바로 가기 …`~팩스 표 각주 1 (복사 사양 제목 직전, 500자, p626 의 49%). **p626 만 검색돼도 p625 구간을 붙일 수 있고(역방향), p625 가 검색되면 p626 구간을 붙인다.**

## 현재 후보 (운영 청크 `68b2adc8…`, 1,108개 기준)
- 연결 20개(전부 `scripts/build_footnote_links.py` 의 큐레이션 표에서 생성; `footnote_body` 19 + `table_continuation` 1): `VERIFIED` 20, `TEXT_VERIFIED` 0, `REVIEW_REQUIRED` 0(모두 원본 PDF 렌더 시각 대조; 표 연속 구간 경계도 렌더로 확인). 대상은 `CROSS_PAGE_FOOTNOTE_AUDIT.md` 의 부록 사양 절 사례 8건(잉크젯 3·레이저 5) 안의 각주·연속 행이다.
- 설정표 등 본문 절의 표는 감사하지 않았다(하한). 자동 탐지(`detect_candidates`)는 보수적 휴리스틱이라 번호 충돌 사례를 못 찾는다(`footnote_body` 19개 중 3개만 재발견; 자동 탐지 후보는 이 파일에 포함되지 않음) — 후보 발굴 용도이며 **검색에 쓰면 안 된다**.

## 검증 (`python -m brag.ingest.footnote_links --chunks … --links … [--pdf-dir data/raw]`)
meta 의 청크 SHA(불일치 시 종료 코드 2)·청크 수·links SHA·연결 수, source/target 청크 존재·문서 일치·쪽 일치·방향(1~3쪽 뒤)·자기 참조·중복, 앵커 유일성, 마커 토큰·정의 시작 번호, 구간 지문·길이·모델 범위, `body_parts`, 방향과 relation_type 일치, 표 구간 크기 제한, 번호 충돌 경고(`W_MARKER_COLLISION`, 안내용), `--pdf-dir` 시 PDF 텍스트와 앵커·지문·수치·단위·모델 대조, 청크 파일 SHA 불변. 오류가 0이어야 쓸 수 있다.
생성: `python scripts/build_footnote_links.py --chunks … --out data/footnote_links.jsonl`(큐레이션 표는 스크립트 안, 질문·Gold 입력 없음, links·meta 모두 바이트 동일하게 재현).
검색 계층 로더: `load_links_checked(links, chunks)` — 시작할 때 청크 SHA 가 기준과 다르면 `SidecarMismatch` 로 거부.

## 청크가 바뀐 뒤 재생성·재검증 절차 (PR #91 적용 후, Trial v3 적용 후 등)
1. 새 청크 파일을 만든다(별도 승인·B 재색인과 같은 청크 SHA 사용).
2. `python -m brag.ingest.footnote_links --chunks <새 청크> --links data/footnote_links.jsonl --pdf-dir data/raw` — SHA 불일치(`E_CHUNKS_SHA`)로 실패하는 것이 정상이다.
3. `python scripts/build_footnote_links.py --chunks <새 청크> --out data/footnote_links.jsonl` 로 재생성한다. 앵커가 사라진 연결은 생성 단계에서 실패한다(예: Trial v3 replace 로 `laser_ko:p0625:0001`·`p0626:0001` 이 없어지면 p625→626 표 연속과 p626→627 각주 연결 2개가 무효 → 큐레이션 표에서 제외하거나 새 청크 기준 앵커로 수정).
4. 2번 명령을 다시 실행해 오류 0, 새 `chunks_sha256` 이 meta 에 기록됐는지 확인하고, 변경된 연결은 원본 PDF 렌더로 다시 대조한다.
- **줄바꿈(LF) 유지**: `chunks_sha256` 은 청크 파일 **전체 바이트**의 SHA-256 이므로 LF 와 CRLF 가 다르면 내용이 같아도 불일치한다. 청크를 재생성할 때 기존 LF 형식을 유지하고, 운영 청크 파일의 줄바꿈을 손으로 바꾸지 않는다. SHA 불일치가 나면 검증기를 우회·완화하지 말고 원인(내용 변경인지 줄바꿈 변환인지)을 확인해 재생성·재검증한다.
- **#91 반영 후**: 새 청크 기준으로 sidecar 와 meta 를 재생성하고, PDF 렌더 대조를 포함해 재검증한다(위 2~4번).
- **Trial v3 replace 적용 시**: 제거된 청크 ID 를 참조하는 연결과 무효가 된 연결(위 p625→626·p626→627)을 별도로 확인하고, 재생성 뒤 연결 수와 meta 의 `link_count` 가 의도한 값인지 본다.
- PR #91 은 잉크젯 455~465·레이저 620~632 쪽을 바꾸지 않으므로 이 연결의 구간 지문은 그대로이나 청크 SHA 가 바뀌므로 위 절차는 필요하다.
- Trial v3 replace 는 청크 1,108 → 1,113개이고 위 2개가 무효가 된다(시뮬레이션 확인, 나머지 18개 유효).

## B(검색) 사용 계약 (제안 — A는 검색·리랭킹 코드를 바꾸지 않는다)
1. 시작할 때 `load_links_checked` 로 청크 SHA 를 확인한다. 최종 후보에 `source_chunk_id` 가 있으면 `links_by_source()`(VERIFIED·TEXT_VERIFIED)로, `target_chunk_id` 가 있으면 `links_by_target()`(양방향 table_continuation 만)으로 조회한다. **REVIEW_REQUIRED 는 쓰지 않는다. footnote_body 는 역방향으로 쓰지 않는다.**
2. 추가 근거는 `attachment(link, chunks, retrieved)` 가 돌려주는 **필요한 구간만**(각주 본문 또는 표 연속 구간) 붙인다. 다음 쪽 전체를 붙이지 않는다. 기본은 공백 정규화 텍스트이고, 표의 줄바꿈이 필요하면 `attachment(..., raw=True)` 로 원문 줄바꿈을 그대로 받는다(정규화 구간과 원문 위치가 맞지 않으면 ValueError). 같은 원표에 각주가 여러 개면(p462→463 6개, p456→459 4개) 질문과 겹치는 연결만 고르는 규칙(단어 겹침 등, 질문·qid 하드코딩 금지)은 B 설계 영역이다.
3. 출처는 구간이 실제로 있는 청크의 `chunk_id`·쪽 그대로 유지한다(원표 쪽으로 바꾸지 않는다).
4. **인용 가능 hits(조건부 계약, C 확인 전 확정 아님)**: 응답 인용은 최종 단계 hits 의 청크만 허용된다(`convert.py`, `chunk_id` 기준). B 제안: 같은 `chunk_id`·쪽을 유지한 채 본문만 필요한 구간으로 줄인 hit 를 만든다. 이 형태가 C 의 인용 검증·생성 컨텍스트와 호환되는지는 **C 의견을 확인한 뒤에만 확정**한다. C 합의 전에는 이 PR 이 hit 형태를 정하지 않는다.
5. 같은 대상 쪽의 연결은 묶어 한 번만 추가하고, 기존 Top K 정상 근거를 밀어내지 않는 별도 슬롯 상한을 B 가 정한다(인접 쪽 전체로 교체하면 회귀가 있었다는 B 측정 참고).
6. 구현 전 측정(승인 전 유료 실행 없음): 추가 컨텍스트 토큰, 확정 비용·P95, 사양·비교·QSG 회귀(Top K 밀림), 진단군. 진단군 결과는 in-sample 이라 일반화로 말하지 않는다.

### 길이 정보 (문자 수이며 토큰 실측이 아님)
- footnote_body 19개 구간 평균 약 55자(최대 217자: 모델 그룹 각주 3), 대상 쪽 평균 약 1,232자. table_continuation 은 source 494자·target 500자(각 쪽의 약 절반).

## 다른 데이터 변경과의 관계
- **PR #91(방향 기호 복원)**: 위 재생성 절차 참고. 이 연결의 쪽은 바뀌지 않는다.
- **Trial v3(레이저 p625·p626 구조화, B 실험)**: replace 시 청크 1,108 → 1,113개, 위 2개 연결 무효. 이 PR 은 Trial v3 를 적용·재색인하지 않는다.
- **Trial v3 파생 머리말 정책(A 의견)**: NOAID(`[검색 보조]` 없는) 변형을 우선한다. 원본 PDF의 실제 표 제목·항목명·모델명·사실을 출처·적용 관계가 분명할 때 구조적으로 재배치하는 것은 검토할 수 있으나, 원문에 없는 설명이나 정답을 유도하는 보조 문구는 추가하지 않는다. 라벨로 구분된 파생 `항목/적용 모델/값` 머리말은 원문 값만 옮기는지 별도 검수 후 허용 여부를 정한다.

## 한계
사양 절(부록) 중심 감사이며 본문 전체의 표·각주를 감사한 결과가 아니다. 자동 탐지는 후보 발굴용이고 검색에 쓰지 않는다. 이 메타데이터만으로 검색·정답률 개선은 입증되지 않았다. 앵커는 위치 식별용 짧은 원문 구절(≤90자)이며 PDF·청크 본문은 포함하지 않는다. 모델 그룹별 각주의 그룹-행 대응은 PDF에 명시돼 있지 않아 본문 전체 연결을 택했다.
