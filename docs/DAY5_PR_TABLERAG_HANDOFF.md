# Day-5 PR-TableRAG — B(검색·최적화) / C(생성·운영) 인계 · 적용 · 롤백

상태: **후보 전용.** 최종 Day-5 출제 범위·채점 정책이 공지되기 전까지 운영(main·서버·제출)에 반영하지 않는다.
원본 PDF·청크 본문·색인·벡터는 커밋하지 않는다(로컬 파생물, 아래 재생성 명령 참고).

## 0. 산출물 요약

| 항목 | 값 |
|---|---|
| 기존 기준 청크 | `chunks_sub400o3p_tf_af.jsonl` 3,055개, SHA-256 `556be51cfcd2863204f63b894eea14c40eeb1789883f2702a357b23adba78cb7` (#129, **바이트 불변**) |
| D0 (일반 청킹) | 3,099개 (+44), SHA `98bd60667e277e12d18eb2d57694824c4ad0a4346965fd018ab3bb5ebbb9acde`, 색인 `data/index.sub400o3ptf_af_bro_v3_d0` |
| **D1 (관계 보존 청킹)** | 3,299개 (+244), SHA `d36f9127cc9df1ce16197afef23478032335d4675cacc4d7c13e68fa9a516fc3`, 색인 `data/index.sub400o3ptf_af_bro_v3_d1` |
| 임베딩 | `text-embedding-3-small` 1,536차원. 기존 3,055 벡터 **재사용·동일 확인**, D0 44개·D1 244개만 신규(최종 색인 기준 46,535 토큰. 청크를 고치기 전에 만든 첫 D1 색인 33,401 토큰은 폐기했으므로 실제 지출은 79,936 토큰, 약 $0.0016) |
| 관계 사실 저장소 | `.cache/day5/build/facts.jsonl` 180건(사양표 167 + 소개·홍보 13), 아래 2절 스키마 |
| 설정 | `configs/experiments/DAY5_v13_bro_v3_d0.yaml` / `_d1.yaml` (#129 운영 후보 v13 구성 그대로, data 경로만 교체) |
| 평가셋 | `eval/day5_dev_v3.jsonl` 30문항(정답형 28 + 정상 거부 2), `gold_status=DRAFT_A` |

재생성: `exp_day5/README.md` 의 재현 순서(③ 빌드 → ⑥ 증분 색인 → ⑦ 검증). 결과는 결정적(두 번 만들어 바이트 동일 확인).

## 1. B 에게 — 검색

### 1.1 신규 청크 구조 (D1)
`chunk_id = {document_id}:p{PDF쪽:04d}:{seq:04d}`, 내부 document_id `bro_inkjet_t830`, `bro_laser_l2805`.

| seq | chunk_type | 내용 | applicable_models | model_tag_source |
|---|---|---|---|---|
| 0001~ | text | 홍보·표지 쪽 원문(+조각, 400자·겹침 3줄 기존 규칙). 사양표 쪽·범위 밖 제품 소개 쪽은 **제외** | 문서 대상 전체(표지는 DCP-T730DW 만) | document / manual_fix |
| 0201~ | table_row | **모델별 사양 사실 1건** `모델 \| 구역 > 항목 \| 값` + 각주 문장 + 출처 쪽 | 단일 모델 | table_row |
| 0301~ | table_row | **비교 사양 행**: 같은 항목·같은 측정 조건(모드·기준·조건)인 모델 값만 한 청크에 | 값이 있는 모델들 | table_row |
| 0501~ | text | 제품 소개 글머리(잉크젯 4쪽, 열 기하 귀속), 홍보 문구(원문 인용 검증) | 단일 모델 | section / manual_fix |
| 0801 | footnote | 각주 범례·안내문(7쪽 값의 각주 정의는 6쪽) | 문서 대상 전체 | document |
| 0901 | text | 원문을 색인하지 않은 쪽의 안내 스텁(쪽 커버 계약용, 사실 없음) | 문서 대상 전체 | manual_fix |

- 사실 청크는 모델명·값·각주 문장이 **한 청크 안에** 있다. 값과 각주가 서로 다른 쪽이면 `출처:` 줄에 `(각주 정의 6쪽)`이 붙는다.
- 표의 `-`/`―` 칸은 원문 그대로이며 `출처:` 줄에 "표에 '-'로 표기됨"이 붙는다. **미지원으로 해석하지 않는다**(3절).
- 범위 밖 모델명은 신규 청크 본문에 없다(검증기 [5]). D0 에는 4개 청크에 있다.

### 1.2 관계 사실 저장소 스키마 (`facts.jsonl`, sidecar)
`fact_id, document_id, response_document_id, pdf_page, table_id, row_id, column_id, model, section, attribute_raw, attribute_normalized, value_raw, value_lines, value_status(stated|explicit_support|dash_marked|promotional), value_normalized, unit, qualifier, measurement_standard, measurement_mode, paper_size, paper_size_label, condition, footnote_ids, footnote_texts, footnote_source_pages, footnote_unresolved, applicability{type, covers_columns, other_models_in_cell, basis}, source_bbox, source_chunk_ids, page_chunk_ids, extraction_method, verification_status`.
핵심 키는 **모델 + 항목 + 측정 조건 + 출처 셀**. 원문 값(`value_raw`)과 정규화 값을 분리했고, `최대`·`약`·`(흑백)/(컬러)`·각주는 정규화에서 지우지 않는다. 불확실하면 `value_normalized=null`.

### 1.3 검색 인터페이스 (옵션, 기본 꺼짐)
`retrieval.factory: exp_day5.relation_retrieval:build_retriever` + `optimization.relation.{facts, max_inject, place}`.
- 질문의 (명시 모델, 항목, 모드)를 읽어 사실 청크(+모델 2개 이상이면 비교 행)를 후보에 **주입**한다. 모델이 없거나 항목을 인식 못 하면 기존 결과 그대로.
- `place=extend`: 기존 후보를 그대로 두고 풀만 넓힘(재정렬 입력용, `top_k` 초과 가능) — 권장 검토안.
  `place=after3`: 기존 상위 3 보호 후 삽입 / `front`: 앞에 삽입(DEV30 회귀로 비권장).
- 항목 동의어는 `relation_retrieval.LEXICON` 한 곳(문항별 규칙 없음).

### 1.4 모델·조건별 회수율 (오프라인, Hybrid 후보까지 — 재정렬 미포함)
MAXIMUM30 개발셋(정답형 28):

| 구성 | Hit@5 | Full@5 | MRR | 값 회수@5 | 값-모델 연결@5 | 범위 밖 모델 청크@5 |
|---|---|---|---|---|---|---|
| D0 | .929 | .714 | .772 | .723 | .054 | 16 |
| D1 | .964 | .786 | .870 | .807 | .702 | 0 |

재정렬 입력 풀(Hybrid 20 [+주입 ≤6]): D1 값 회수 .920 · 연결 .824 → D2(extend) .961 · .866, 풀 Full 은 .893 로 같다(남은 미회수는 설명서 쪽 근거 3문항 = D5-020·022·029).
DEV30(기존) 회귀: Hit@5 기존 .963 → D0 .963 → **D1 .926**(T-003 한 문항, 정답 청크 순위 5→6, minmax 정규화 풀 변화 부수 효과, @20 은 1.0) → D2(after3) .889 / D2(front) .889.
`값-모델 연결` 지표는 D0 의 원문 텍스트가 구조상 불리하게 정의되어 있다(모델명이 값과 같은 줄에 없음). 해석에 주의.

## 2. C 에게 — 생성·운영

- **공식 document_id 매핑**(`configs/base.yaml api.document_ids`, 내부 ID → 응답 ID): `bro_inkjet_t830 → BRO-INKJET-T830`, `bro_laser_l2805 → BRO-LASER-L2805`. 기존 4종 불변. 인용은 청크 → 응답 ID 변환 후 `page_start` 그대로(PDF 쪽, 1부터). **레이저 브로슈어는 인쇄 쪽번호가 PDF 쪽과 다르다**(PDF 1쪽 = 인쇄 `2`).
- 출처 구분: 사실 청크 첫 줄 `§ 브로슈어 사양표`·`출처: 브로슈어 BRO-… N쪽`. 설명서 청크와 구별된다. 질문에 출처가 지정되면 그 문서 사실을 우선(브로슈어/설명서 우선순위 규칙은 두지 않았다).
- 조건·각주·측정 기준: 청크 본문에 `각주 (iv): 자동 문서 급지대가 있는 모델은 ISO/IEC 24735 기준.` 형태로 들어 있다. 답변은 값과 기준을 같이 말해야 한다(예: ESAT=ISO/IEC 24734, 에코 모드는 별개 값).
- **프롬프트 v13 관찰(D5-010)**: 사양표에 이더넷·다목적 용지함이 기재되지 않은 DCP-T730DW 를 "해당 기능이 없습니다"로 답했다(미기재 → 미지원 변환). 정답 모델 집합은 맞았다. 미기재 문구 규칙을 C 가 검토해 달라("표에 기재되지 않음"으로 말하기).
- 부분 답변 실패(D5-027): 평판 스캔 속도는 있으나 ADF 속도는 없는 질문에서 D0·D1 모두 `insufficient_evidence`. 부분 답변 정책은 C 소관.
- 관계 근거 전달 형태: 현재는 청크 그대로 전달(별도 구조화 전달 없음, 기존 X9 실패 반영). 사실 청크 1개 ≈ 60~90 토큰.
- 실측 입력 토큰(비운영 구성, 30문항): D0 약 9.3만, D1 약 9.9만(+6~8%), 출력 D0 약 1.5만 → D1 약 1.0만(−35%), 비용은 D1 이 약 8% 낮음.

## 3. 규칙 (데이터 계약)

1. 미기재·문서 적용 범위 밖을 **미지원 사실로 만들지 않는다**. 표의 `-`/`―` 는 `dash_marked` 로 원문 그대로.
2. 서로 다른 측정 기준·모드·용지 조건의 값을 동일시하지 않는다(비교 행 청크는 같은 조건끼리만).
3. 범위 밖 모델(DCP-T236·T436W·T536DW, HL-L2400D, MFC-T935DW)은 열 경계 복원에는 쓰되 대상 모델 값으로 귀속하지 않는다. 공용 열(`MFC-T930DW/MFC-T935DW`)·병합 셀은 `applicability` 에 걸친 범위를 기록한다.
4. 브로슈어 수치는 계산·추정해서 만들지 않는다.

## 4. 적용 절차 (후보 평가용, 운영 아님)

1. 브랜치 `exp/A-day5-pr-tablerag` 를 받는다. PDF 2종은 공식 URL 에서 받아 `data/raw/` 에 둔다(SHA-256·쪽수 일치 확인, `exp_day5.build` 가 검사).
2. `python -m exp_day5.build ... --base-chunks <#129 청크>` → `data/processed/chunks_sub400o3p_tf_af_bro_v3_d1.jsonl`.
3. `python -m exp_day5.index_v3 --env-file ... --reuse-index <#129 index> --reuse-chunks <#129 청크> --index-dir data/index.sub400o3ptf_af_bro_v3_d1` (신규 청크만 임베딩).
4. `python -m exp_day5.verify_v3 --tag d1 ...` 와 `python scripts/verify_handoff.py --chunks ... --eval eval/day5_dev_v3.jsonl --skip-pdf` 로 확인(기존 55건 `model_tag_source=document` 위반은 #129 데이터에 이미 있던 것, 이번 변경과 무관).
5. 실행: `--config configs/experiments/DAY5_v13_bro_v3_d1.yaml` (B 환경에서는 로컬 재정렬 `xrr20` 포함 그대로 쓰면 된다).
6. **B 승인 항목**: `data/manifest.json` 2건 추가, `configs/base.yaml api.document_ids` 2줄(`add_doc.py` 절차와 동일, 테스트 `test_every_manifest_document_has_response_id` 가 둘의 동시 변경을 요구).

## 5. 롤백

- 데이터·색인은 **새 경로**(`..._bro_v3_d0|d1`)라 기존 `chunks_sub400o3p_tf_af.jsonl`·`index.sub400o3ptf_af` 는 한 번도 수정되지 않았다. 설정을 `B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml` 로 되돌리면 #129 와 동일 동작.
- 변경 파일 되돌리기: `data/manifest.json`·`configs/base.yaml` 의 신규 2건 제거(두 변경은 함께), `configs/experiments/DAY5_*`·`exp_day5/`·`eval/day5_dev_v3.jsonl`·`docs/DAY5_*` 삭제. 서버·운영 설정은 건드리지 않았다.
- v3 데이터 파일·색인은 삭제해도 기존 운영 후보에 영향 없다.

## 6. 11/27 팀 병렬 검토용 인계 (Draft PR)

### 6.1 구성 D0 / D1 / D2 / D3 (모두 `extends: B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml` = #129 운영 구성, 리랭커·doc_coverage 유지)

| 구성 | 설정 | 무엇이 다른가 |
|---|---|---|
| 대조군(v2) | `DAY5_prod_base.yaml` | #129 데이터(브로슈어 없음). 기존 질문 회귀 확인용 |
| **D0** | `DAY5_v13_bro_v3_d0.yaml` | 브로슈어 일반 청킹(쪽 원문 + 조각). 데이터 비교 기준선. **#132 와 바이트 동일** |
| **D1** | `DAY5_v13_bro_v3_d1.yaml` | 관계 보존 청킹(모델별 사실·같은 조건 비교 행·각주·범례) |
| **D2** | `DAY5_v13_bro_v3_d2_prepend.yaml` | D1 + 관계 검색(운영 검색기 `RuleReranker` 를 감쌈, 사실 칸을 후보 맨 앞에 주입). 구 실험용 `d2_extend`·`d2_after3` 도 같은 래퍼 사용 |
| **D3** | `DAY5_v13_bro_v3_d3_xdoc.yaml` | D2 + 교차 문서 연결(`optimization.relation.cross_doc: true`) |

### 6.2 데이터·벡터 재사용 (경로는 이 PC 기준, Git 에 없음)

| 항목 | 경로 | 청크 수 | SHA-256 |
|---|---|---|---|
| 기존 #129 청크 | `C:\dev\brag-a-129-lite\data\processed\chunks_sub400o3p_tf_af.jsonl` | 3,055 | `556be51cfcd2863204f63b894eea14c40eeb1789883f2702a357b23adba78cb7` |
| D0 청크 | `C:\dev\brag-a-day5-prtr\data\processed\chunks_sub400o3p_tf_af_bro_v3_d0.jsonl` | 3,099 (+44) | `98bd60667e277e12d18eb2d57694824c4ad0a4346965fd018ab3bb5ebbb9acde` |
| D0 색인 `index_meta.json` | `...\data\index.sub400o3ptf_af_bro_v3_d0\` | 벡터 3,099 | `e0ab7dedd0cf6093a79ef2a5d9d389f6249b45ea9be033138f96f87a0fde323b` |
| D1 청크 | `...\data\processed\chunks_sub400o3p_tf_af_bro_v3_d1.jsonl` | 3,299 (+244) | `d36f9127cc9df1ce16197afef23478032335d4675cacc4d7c13e68fa9a516fc3` |
| D1 색인 `index_meta.json` | `...\data\index.sub400o3ptf_af_bro_v3_d1\` | 벡터 3,299 | `9740cb558b98fa6cdf6a9fedc744f43905681006deb4d9ef2675fe0c7f037d1f` |
| 관계 사실 저장소 | `...\.cache\day5\build\facts.jsonl` | 180건 | `a8fa1439dc46c348346bb88713506f0cd0cd1f197ef4a5639c040b738b75670f` |
| 원본 PDF | `...\.cache\day5\raw\BRO-INKJET-T830.pdf` (8쪽) / `BRO-LASER-L2805.pdf` (6쪽) | — | `9e91abc9a92ca6fa0e7ff5178b2228d5fa931732b4cde043a616051524f7adad` / `74f6a2f8f628ae346593f52b6d330a0cba95e2f8f9f4edc53d5f2c27e9988949` |

기존 3,055청크는 D0·D1 모두 바이트 불변, 기존 3,055 벡터는 값 동일(`verify_v3` [1]). 신규 청크만 임베딩(D0 44개·D1 244개).
**증분 색인 재현**(다른 PC): ① PDF 2종을 공식 URL 에서 받아 SHA·쪽수 확인 후 `.cache/day5/raw/` ② `python -m exp_day5.build --raw .cache/day5/raw --out .cache/day5/build --base-chunks <#129 청크>` (결정적, 같은 SHA) ③ `python -m exp_day5.index_v3 --env-file <.env> --chunks <v3 청크> --reuse-index <#129 index> --reuse-chunks <#129 청크> --index-dir <새 경로>` (신규 청크만 임베딩, `--dry-run` 으로 사전 확인) ④ `python -m exp_day5.verify_v3 ...`. 자세한 명령은 `exp_day5/README.md`.

### 6.3 Codex 공통 v3 데이터 PR #132 와의 중복·병합 의존성

- #132(`feat/A-day5-public-v3`, 공통 manifest·ID 매핑·D0)와 **같은 3개 파일**을 건드린다: `data/manifest.json`(같은 2항목), `configs/base.yaml`(같은 `api.document_ids` 2줄), `configs/experiments/DAY5_v13_bro_v3_d0.yaml`.
- 충돌 방지를 위해 이 PR 의 위 3개 파일은 **#132 의 내용과 동일하게 맞췄다**(manifest 는 `note` 문구, D0 yaml 은 `public_v3` 메타 블록이 #132 쪽 내용). 따라서 어느 쪽이 먼저 병합돼도 3개 파일은 충돌하지 않는다. D0 청크는 두 작업이 독립적으로 만들어 **SHA 가 같다**(`98bd6066…`, 교차 재현 확인).
- **권장 병합 순서: #132 → 이 PR.** 이 PR 은 #132 의 공통 manifest·ID 매핑·D0 에 의존하는 *D1/D2/D3 후보*(facts·관계 청킹·관계 검색·평가셋·분석)만 더한다. #132 에 없는 것: 관계 사실 저장소, D1 청킹, D2/D3 검색, MAXIMUM30 평가셋, DEV30 회귀 분석.
- 이 PR 은 어떤 운영 기본값(`src/`·서버·기본 설정)도 바꾸지 않는다. 신규 데이터를 쓰려면 위 6.1 의 실험 설정을 명시해야 한다.

### 6.4 리뷰 요청

**B (@lsh0555 임서현) — 검색·성능 호환성**
1. D0/D1/D2/D3 를 **운영 구성(로컬 리랭커 포함)** 에서 DEV30 + `eval/day5_dev_v3.jsonl` 로 비교(독립 2회 이상 권장; 이쪽 결과는 1회).
2. `exp_day5/relation_retrieval.py` 가 운영 검색기(`RuleReranker`)·`search_stages`·`find_vector_index`(doc_coverage)·`extra_rows` 와 호환되는지. 특히 D1 사실 청크가 `table_row` 라 **보충 칸(max 8·300자)으로만** 들어가고 리랭커 풀 밖이라는 점.
3. DEV30 T-003: D1 에서 정답 청크가 Hybrid 후보 풀(20) 경계(19위)에서 신규 브로슈어 청크 2개에 밀려 빠짐 → 풀 크기·정규화·청크 유형 조정 필요한지.
4. 소유 경로 변경 없음 확인(`src/`·`configs/base.yaml` 은 #132 와 동일).

**C (@hodumaru111 최성호) — 인용·생성 호환성**
1. 값 쪽(7쪽)과 각주 정의 쪽(6쪽)이 다른 사실 18건: 값 청크만 인용하면 7쪽 evidence 만 나가고, 범례 청크도 인용하면 두 쪽이 나간다(변환 코드 검증됨). 범례 청크를 인용하도록 프롬프트/인용 정책이 필요한지.
2. 같은 사실이 브로슈어·설명서에 있을 때 인용 문서 선택(T-013: 브로슈어 청크엔 "최대" 없음).
3. 생성 단계 관찰: 미기재 → "기능 없음" 변환(D5-010), 부분 답변 부재(D5-027), 근거 없음 문항의 부분 답(T-031). 프롬프트는 건드리지 않았다.
4. `docs/DAY5_DEV30_REGRESSION_TRIAGE.md` 의 gold 후보 3건(`docs/DAY5_DEV30_V3_GOLD_CANDIDATES.jsonl`) 원문 대조 확정.

**공통**: `docs/DAY5_EVALSET_REVIEW_SHEET.md` 로 MAXIMUM30 30문항 원문 대조 검수(모든 문항 `DRAFT_A`).

### 6.5 상태
운영 구성 MAX30(D0/D1/D2/D3, 각 1회) 완료 — 결과는 `DAY5_PR_TABLERAG_FINAL.md` 10.5. 요약: 숫자 문자열 대리 Composite D0 74.0 / D1 71.6 / D2 72.7 / D3 72.3 — **이 대리 순위는 정정됨**: 의미 채점(같은 실행 기록, 11/24 DEV40 채점 기준 재현 검증된 채점기)으로는 D0 70.1 / D1 73.2 / D2 73.9 / D3 76.9 (`DAY5_PR_TABLERAG_FINAL.md` 10.8, `DAY5_SUFFICIENCY_ROOT_CAUSE.md` 8절). 전체 토큰 D0 134.3k / D1 133.6k / D2 127.6k / D3 128.5k. **1회 실행·자기 채점이라 우열 확정은 아니며** 운영 채택 판단은 보류, B 의 독립 2회 이상 재확인이 필요하다. 생성 과제(D5-021·027 등 필요 값이 컨텍스트에 있었는데 틀림)는 C 소관.

### 6.6 B 검수(#132·#133 코멘트) 대응 — 11/27

**팀 데이터 패키지(서현님 바로 테스트용, 팀 내부 전용)**: `C:\dev\brag-a-day5-prtr\.cache\day5\handoff\BROTHER_RAG_DAY5_PRTR_TEAM_DATA.zip`(44,503,250 B, SHA-256 `d74f8bc6d684da6b031312ce7d92ddea18edd9f9db4fd088aab885b8a98beb6b`). 내용: D0·D1 청크(3,099/3,299), D0·D1 색인 전체, `facts.jsonl`(180건), `SHA256SUMS.txt`, `verify_day5_package.py`, `README_HANDOFF.md`. 저장소 루트 기준 상대 경로 그대로이고 풀면 바로 쓸 수 있다. **원본 PDF·#129 기존 데이터·API 키·`.env`·비공개 문항·실행 기록은 넣지 않았다**(PDF 는 `README.md` 자료 이용 절에 따라 공식 URL·SHA-256 으로 대신, `README_HANDOFF.md` 4절). 새 임베딩·데이터 재생성 없이 기존 산출물만 복사했고, 임시 폴더에 풀어 `verify_day5_package.py` 전부 통과(해시 208개, 앞 3,055줄 = #129 바이트 동일, 색인 벡터 순서·차원, facts↔청크). 저장소(Git)에는 넣지 않는다.

**D2 facts 반입·import 경로**
- 설정 키 `optimization.relation.facts` 는 **저장소 루트 기준 상대 경로** `.cache/day5/build/facts.jsonl` 이다(저장소 밖이 아니라 `.gitignore` 된 로컬 캐시). 파일이 없거나 경로가 다르면 시작 시 오류(조용히 꺼지지 않음). 패키지를 저장소 루트에 풀면 그 자리에 놓인다.
- `retrieval.factory: exp_day5.relation_retrieval:build_retriever` — `exp_day5` 는 `src/` 밖 패키지라 **저장소 루트가 import 경로**(`PYTHONPATH=".;src"`)에 있어야 한다. 기본 `pytest -q`(CI)는 `tests/` 만 돌리며 `exp_day5` 는 `PYTHONPATH=".;src" python -m pytest exp_day5` 로 따로 돌린다(35개).
- 서버 반입 시: facts 파일 + `exp_day5/relation_retrieval.py` 만 필요(PDF·`grid.py`·`build` 불필요). 서버 반영은 이번 범위가 아니다.

**v16 lean 호환성 위험 (B 지적, 기록)**
- #131 lean(v15·v16)은 `extra_rows` 를 8×300 → 4×200 으로 줄인다. D1 사실 청크는 `chunk_type=table_row` 라 보충 칸으로만 들어가고(리랭커 풀 밖) 보충 칸은 검색 순위순 앞 N개를 질문 관련 줄만 `max_chars` 안에서 자른다 → lean 에서는 사실 청크가 더 잘리거나 빠진다(300자 초과: 사실 5%·비교 행 23%, 200자 기준이면 더 많음).
- 이번 운영 구성 비교(D0~D3)는 모두 **v13 r8(8×300)** 위에서 했다. v16 lean 위 측정은 하지 않았다 → **v16 lean 위에서 D1/D2 를 다시 재야 한다**(패키지 README 6절의 `extends` 예시로 설정을 만들 수 있다). D2 는 사실 칸을 후보 맨 앞(`place: prepend`)에 놓아 4칸 중 우선권을 갖게 한 구성이다.
- 사실 청크를 `table_row` 가 아닌 유형으로 바꿔 리랭커 풀에 넣는 방안은 검토만 했고 **구현·측정하지 않았다**(청킹 반복 변경 금지 지시).

**검색 후보 경쟁(T-003 유형)**: B 가 (b)(c) 대책을 검색 전용으로 테스트 중이라 이쪽에서 중복 개발하지 않았다. 사실관계(점수 확인)는 `DAY5_DEV30_REGRESSION_TRIAGE.md` 3절.

**신규 브로슈어 포함 MAXIMUM30 개발셋 정보(B 의견 4 "브로슈어가 정답인 문항 없음"에 대한 답)**: `eval/day5_dev_v3.jsonl` 30문항(정답형 28 + 정상 거부 2). 정답 쪽에 브로슈어가 들어가는 문항 **28개**(브로슈어만 20, 브로슈어+설명서 8). 18개 유형(단일 사양, 모델별 다중 사양, 조건부 수치, 최대·최소, AND/OR, 오귀속 함정, 출처 구분, 사양+절차, 일부 답변, 정상 거부 등), 다중 모델 질문 9개, 측정 조건·각주가 필요한 문항 12개. 모든 문항 `gold_status=DRAFT_A`(작성자 A 1인, D1 설계 지식 보유 → **D1 에 낙관적일 수 있음**). 사람 교차 검수용 시트 `docs/DAY5_EVALSET_REVIEW_SHEET.md`(문항·정답·근거 쪽·사실 ID·확인 포인트·체크박스). 기존 blind58·MAX15·MAX15B·공식 비공개 문항은 쓰지 않았다. 독립 세트(B 작성)는 아직 없다.

**B 의견 1(모델 오귀속)**: D0 의 문서 단위 태그 위험은 실제로 있다(D0 청크 중 4개에 범위 밖 모델명, 잉크젯 D0 청크 29개는 문서 단위 태그로 3개 모델 공통(표지 쪽만 DCP-T730DW 로 좁힘)). D1 은 모델별 사실 청크가 단일 모델 태그이고 값 열 귀속을 벡터 선으로 복원해 이를 막는다(`audit_quality` A: 문제 0). 다만 운영 구성 MAX30 에서 오귀속 노출은 D0·D1 모두 0건이라 **이득이 측정으로 입증되지 않았다**(10.5).

**C 인계 — 출처·측정 조건 정책(결정 필요)**: B 가 제안한 "설명서 사양표 우선, 브로슈어는 보조로 같이 인용" 규칙을 포함해, 같은 항목에 브로슈어·설명서 값이 있을 때 (1) 어느 문서를 우선 인용할지, (2) 측정 조건이 다르면(ESAT vs 에코 모드, 용지 조건, 한정어 "최대" 유무, 각주 조건) 서로 다른 값으로 둘지, (3) 7쪽 값의 각주가 6쪽에 있을 때 범례 청크를 함께 인용할지는 **프롬프트·인용 정책이라 C 소관**이다. 사실관계: 조사한 약 12개 속성에서 브로슈어-설명서 값 충돌은 없었다(충돌을 만들지 않음). 브로슈어에 "최대"가 빠진 값이 있다(예: 복사 해상도 `600×600 dpi` vs 설명서 `최대 600 x 600 dpi`, T-013). 프롬프트는 건드리지 않았다.
