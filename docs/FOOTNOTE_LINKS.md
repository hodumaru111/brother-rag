# 표·각주 쪽 간 연결 sidecar (`data/footnote_links.jsonl`)

상태: **A 오프라인 후보** — 검색·색인·운영에 연결돼 있지 않다. 청크 본문·`chunk_id`·임베딩·색인은 바뀌지 않는다.
메타데이터만 만든 상태이므로 **검색 성능 개선을 입증하지 않는다**(검증은 "원문과 연결이 맞는가"이지 "검색이 좋아졌는가"가 아니다).

## 왜 필요한가
매뉴얼은 PDF 1쪽 = 청크 1개다. 사양표 값은 앞 쪽에, 그 값의 조건(각주)이나 표의 제목·나머지 행은 다음 쪽에 있으면 청크에서 연결이 끊긴다.
예) 잉크젯 p459 `최대 용지 용량 ³ 최대 80매`의 각주 3(`한 번에 Letter/A4 크기 이상인 용지 1매만…`)은 p460, 레이저 p625 `팩스 사양` 표 제목·`MFC 모델` 조건과 p626 `바로 가기 … 10 위치` 행.

## 파일 형식 (JSONL, 한 줄에 연결 하나, `schema_version: 1`)
| 필드 | 의미 |
|---|---|
| `link_id` | 결정적 ID(`문서:p원표->p각주:fn번호:해시`) |
| `document_id`, `relation_type` | 문서. `footnote_body`(번호가 있는 각주 본문이 뒤 쪽에 있음) / `table_continuation`(표 제목·조건은 앞 쪽, 행은 뒤 쪽) |
| `source_chunk_id`, `source_page` | 표(마커)가 있는 청크 |
| `target_chunk_id`, `target_page` | 각주 본문(또는 연속 행)이 있는 청크, 1~3쪽 뒤 |
| `footnote_marker` | 각주 번호(`table_continuation` 은 null) |
| `source_anchor`, `target_anchor` | 청크 본문에서 **정확히 1번** 나타나는 8~90자 원문 구절(위치 식별용). 서로 다른 표의 같은 번호를 구분하는 유일한 수단 |
| `target_body_sha256` | 각주 본문 창(다음 각주 번호·문장 끝·120자 중 가장 이른 곳까지)의 지문. 원문 텍스트는 저장하지 않는다 |
| `footnote_models` | 각주 본문에 실제로 있는 모델명(확장 없음) |
| `scope_note`, `review_notes`, `evidence` | 표 범위 설명, 검수 메모, 감사 근거·PDF SHA·`render_checked` |
| `status` | `VERIFIED`(원문 앵커 + 원본 PDF 렌더 시각 대조) / `TEXT_VERIFIED`(원문 텍스트 앵커·지문 일치, 렌더 대조 전) / `REVIEW_REQUIRED` |

## 현재 후보 (운영 청크 `68b2adc8…`, 1,108개 기준)
- 연결 20개(전부 `scripts/build_footnote_links.py` 의 큐레이션 표에서 생성; `footnote_body` 19 + `table_continuation` 1): `VERIFIED` 20, `TEXT_VERIFIED` 0, `REVIEW_REQUIRED` 0(모두 원본 PDF 렌더 시각 대조). 대상은 `CROSS_PAGE_FOOTNOTE_AUDIT.md`의 부록 사양 절 사례 8건(잉크젯 3·레이저 5) 안의 각주·연속 행이다.
- 설정표 등 본문 절의 표는 감사하지 않았다(하한). 자동 탐지(`detect_candidates`)는 보수적 휴리스틱이라 번호 충돌 사례를 못 찾는다(`footnote_body` 19개 중 3개만 재발견; 자동 탐지 후보는 이 파일에 포함되지 않음) — 후보 발굴 용도이며 **검색에 쓰면 안 된다**.

## 검증 (`python -m brag.ingest.footnote_links --chunks … --links … [--pdf-dir data/raw]`)
source/target 청크 존재·문서 일치·쪽 일치·방향(1~3쪽 뒤)·자기 참조·중복, 앵커 유일성, 마커 토큰·정의 시작 번호, 각주 본문 지문, 모델 범위 보존, 번호 충돌 경고(`W_MARKER_COLLISION`, 안내용), `--pdf-dir` 시 PDF 텍스트와 앵커·지문·수치·단위·모델 대조, 청크 파일 SHA 불변. 오류가 0이어야 쓸 수 있다.
생성: `python scripts/build_footnote_links.py --chunks … --out data/footnote_links.jsonl`(큐레이션 표는 스크립트 안, 질문·Gold 입력 없음, 결과는 바이트 동일하게 재현).

## B(검색) 사용 계약 (제안 — A는 검색·리랭킹 코드를 바꾸지 않는다)
1. 최종 후보에 `source_chunk_id` 가 들어온 경우에만 `links_by_source()`(VERIFIED·TEXT_VERIFIED)로 연결을 조회한다. **REVIEW_REQUIRED 는 쓰지 않는다.**
2. 추가 근거는 **연결된 각주 본문만**(`target_anchor` 위치부터 각주 한 개 분량) 붙인다. 다음 쪽 전체를 붙이지 않는다(각주 창 평균 54자 vs 대상 쪽 평균 1,232자 ≈ 4%).
3. 출처는 `target_chunk_id`/`target_page` 그대로 유지한다. 응답 인용은 최종 단계 hits 에 있는 청크만 허용되므로(`convert.py`), 각주를 인용 가능하게 하려면 대상 청크를 최종 hits 에 넣어야 한다.
4. 같은 대상 쪽의 연결은 묶어서 한 번만 추가하고, 기존 Top K 정상 근거를 밀어내지 않는 별도 슬롯(상한 N)을 우선 검토한다.
5. 구현 전 측정: 추가 컨텍스트 토큰·확정 비용·P95, 사양 13·비교 8 회귀(Top K 밀림), 진단군(각주 연결이 필요한 사례) 개선 여부. 진단군 결과는 in-sample 이라 일반화로 말하지 않는다.
6. 청크 SHA 가 바뀌면(예: PR #91 기호 복원, Trial v3) `target_body_sha256`·앵커 검증이 깨질 수 있으므로 변경마다 `--pdf-dir` 검증을 다시 실행하고 필요하면 sidecar 를 재생성한다.

## B 연동 정보 (바로 활용용)
- **기준 청크**: 운영 `chunks.jsonl` SHA256 `68b2adc8ef7e919952ea215cd989119c77c0ecb5a28178a592a04dcf15ef387d`(1,108개, `43d7eef` 운영 데이터). 이 SHA 가 아니면 `--expect-chunks-sha 68b2adc8` 이 실패한다.
- **연결 목록**: `data/footnote_links.jsonl` 20개(전부 `VERIFIED`) — 잉크젯 p456→459(4), p458→459(1), p459→460(3), p462→463(6) / 레이저 p623→624(1), p625→626(표 연속 1), p626→627(1), p627→628(1), p630→631(2). 사람이 읽는 목록은 `jq -r '[.link_id,.status,.scope_note]|@tsv'`.
- **검증 명령**: `python -m brag.ingest.footnote_links --chunks data/processed/chunks.jsonl --links data/footnote_links.jsonl --pdf-dir data/raw --expect-chunks-sha 68b2adc8` (오류 0, 종료 코드 0). 재생성: `python scripts/build_footnote_links.py --chunks data/processed/chunks.jsonl --out data/footnote_links.jsonl`(바이트 동일 재현).
- **연결 방식**: 각 레코드는 `source_chunk_id`(표/마커) → `target_chunk_id`(각주/연속 행)이다. `footnote_body` 는 번호가 있는 각주 한 개 분량(`target_anchor` 부터)만 가져오면 되고, `table_continuation` 은 표 제목·조건(source)과 이어지는 행(target)을 **함께 있어야 의미가 완성**되는 쌍으로 취급한다(각주 번호 없음).
- **Top K 밀림 위험**: 각주를 별도 청크로 hits 에 추가하면 최종 Top K(현재 8)의 정상 근거를 밀어낼 수 있다. 연결 슬롯은 Top K 밖 별도 상한으로 두고, 사양 13·비교 8·QSG 회귀로 확인해야 한다.
- **인용 가능 hits 구성**: 응답 인용은 최종 단계 hits 의 청크만 허용된다. 각주를 인용하려면 `target_chunk_id` 가 최종 hits 에 있어야 하며 `page_start`/`page_end` 는 대상 청크의 원래 쪽을 유지한다(쪽 출처를 원표 쪽으로 바꾸지 않는다).
- **길이 비교는 실측이 아님**: 각주 창 평균 54자 vs 대상 쪽 평균 1,232자는 **문자 수 비교**일 뿐이다. 토큰 수·확정 비용·응답 시간은 측정하지 않았다. 검증 계획: (1) 오프라인 토큰 계산(문항당 추가 토큰), (2) 승인된 범위에서 사양·비교·QSG 회귀와 P95/비용 확인, (3) 진단군(각주 연결이 필요한 사례)은 in-sample 이므로 일반화 주장 금지.

## 다른 데이터 변경과의 관계
- **PR #91(방향 기호 복원)**: 바꾸는 쪽에 잉크젯 455~465·레이저 620~632 가 없어 이 연결의 쪽은 영향이 없다. 그러나 청크 SHA 가 바뀌므로 #91 적용 후 청크로 `--pdf-dir` 검증을 다시 실행하고 `--expect-chunks-sha` 를 새 SHA 로 갱신한다.
- **Trial v3(레이저 p625·p626 구조화, B 실험)**: replace 시 청크 1,108 → 1,113개(−2+7)이며 `laser_ko:p0625:0001`, `p0626:0001` 이 사라져 **p625→626 표 연속(L-2)과 p626→627(L-3) 연결 2개가 무효**가 된다(검증기가 `E_SOURCE_MISSING`/`E_TARGET_MISSING`). 나머지 18개는 영향이 없다. 적용 시 새 청크 기준으로 sidecar 를 재생성하거나 해당 2개를 폐기하고 재검증한다. Trial v3 는 이 PR 에서 적용·재색인하지 않는다.
- **Trial v3 파생 머리말 정책(A 의견)**: NOAID(`[검색 보조]` 없는) 변형을 우선한다. 원본 PDF의 실제 표 제목·항목명·모델명·사실을 출처·적용 관계가 분명할 때 구조적으로 재배치하는 것은 검토할 수 있으나, 원문에 없는 설명이나 정답을 유도하는 보조 문구는 추가하지 않는다. 라벨로 구분된 파생 `항목/적용 모델/값` 머리말은 원문 값만 옮기는지 별도 검수 후 허용 여부를 정한다.

## 한계
사양 절(부록) 중심 감사이며 본문 전체의 표·각주를 감사한 결과가 아니다. 자동 탐지는 후보 발굴용이고 검색에 쓰지 않는다. 이 메타데이터만으로 검색·정답률 개선은 입증되지 않았다. 앵커는 위치 식별용 짧은 원문 구절(≤90자)이며 PDF·청크 본문은 포함하지 않는다.
