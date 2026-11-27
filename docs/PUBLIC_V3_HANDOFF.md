# Day-5 PUBLIC-v3 공통 데이터 인계

개발 지원 PR이다. 운영 최종 구성 채택·배포·공식 제출 승인이 아니다. 최신 main `c6ce518`에서 분리한 `feat/A-day5-public-v3`, 작업 경로 `C:/dev/brag-a-day5-common`. PR #76의 manifest → 인용 매핑 → 기존 청크 보존 → 증분 색인 → 검증 순서를 따른다.

## 등록 및 범위

기존 4개 manifest 항목과 공식 ID는 origin/main과 동일하다. 설명서 466+633쪽, QSG 7+2쪽에 브로슈어 8+6쪽을 더해 6종 1,122쪽이다.

| 내부 ID → 공식 인용 ID | 쪽수 | 대상 모델 | PDF SHA256 |
|---|---:|---|---|
| bro_inkjet_t830 → BRO-INKJET-T830 | 8 | DCP-T730DW, DCP-T830DW, MFC-T930DW | 9e91abc9a92ca6fa0e7ff5178b2228d5fa931732b4cde043a616051524f7adad |
| bro_laser_l2805 → BRO-LASER-L2805 | 6 | MFC-L2805DW | 74f6a2f8f628ae346593f52b6d330a0cba95e2f8f9f4edc53d5f2c27e9988949 |

출처 URL·수집 시각·파일 크기는 data/manifest.json. 신규 PDF는 Claude 경로의 .cache/day5/raw에서 읽기 전용 복사 후 다시 SHA·쪽수를 검증했다. 6개 PDF의 실제 위치는 이 worktree의 data/raw/<manifest.file_name>. 재배포 파일은 Git에 넣지 않는다. 레이저 브로슈어 PDF 1쪽은 인쇄 2쪽이다. API pdf_page와 #pN은 항상 PDF 기준 1부터 센다.

## 두 데이터 경로

| 구성 | 설정 | 청크·색인 경로 (저장소 루트 기준) | 확인 상태 |
|---|---|---|---|
| 기존 기본 v2 | configs/base.yaml | data/processed/chunks.jsonl, data/index | 경로·내용 덮어쓰기 없음 |
| 기본 페이지 v3 | configs/experiments/PUBLIC_v3_page.yaml | data/processed/chunks_v3_page.jsonl, data/index.v3_page | 1,122청크 생성·검증. 색인 미생성 |
| 기존 #129 | B_hybrid_minmax_v13_sub400o3p_tf_af_xrr20_k5_mx_sq3nx3_r8.yaml | data/processed/chunks_sub400o3p_tf_af.jsonl, data/index.sub400o3ptf_af | 3,055청크·벡터 유지 |
| #129 + D0 v3 | configs/experiments/DAY5_v13_bro_v3_d0.yaml | data/processed/chunks_sub400o3p_tf_af_bro_v3_d0.jsonl, data/index.sub400o3ptf_af_bro_v3_d0 | 3,099청크·벡터 검증·재사용 완료 |

모든 신규 경로는 이 worktree에 있다. #129 기준 사본은 C:/dev/brag-a-129-lite/data에서, D0 사본은 C:/dev/brag-a-day5-prtr/data에서 읽기 전용으로 복사했다. 기본 페이지 v2 재현본은 .cache/public-v3/chunks_v2_page.jsonl(1,108개), SHA `68b2adc8ef7e919952ea215cd989119c77c0ecb5a28178a592a04dcf15ef387d`로 PR #76과 동일하다. 기본 v3는 이 1,108개를 바이트 그대로 앞에 보존하고 신규 14개를 추가했다. SHA `0bcfee7f14554065624a079bb695cbd34c24bc95c55cef52ce0e1aac47137ebc`.
#129 기준 SHA `556be51cfcd2863204f63b894eea14c40eeb1789883f2702a357b23adba78cb7`.
D0 SHA `98bd60667e277e12d18eb2d57694824c4ad0a4346965fd018ab3bb5ebbb9acde`(기존 3,055 + 신규 잉크젯 29·레이저 15). D0 index_meta SHA `e0ab7dedd0cf6093a79ef2a5d9d389f6249b45ea9be033138f96f87a0fde323b`. D0 색인 파일별 SHA 사전을 파일명 순 JSON으로 직렬화한 지문은 `9a3f55d504193abe8b227f43d3176cb006564d5ac57cd16521ac054b3eebe198`. 임베딩 모델은 설정값과 일치, 1,536차원·3,099벡터. 기존 3,055벡터 값·순서가 동일하고 메타의 reused=3055, embedded=44 및 원본 SHA 계보를 확인했다.

## 재현 및 팀원 설정 연결

기존 scripts/add_doc.py의 SHA·쪽수 확인, 중복 ID 차단, check_prefix 및 증분 색인 계약을 재사용한다. 이미 manifest/매핑이 등록되어 있어 add_doc CLI를 다시 실행하면 중복으로 거부된다. 이 CLI는 기본 활성 경로를 교체하므로 이번 작업에서는 실행하지 않았다. 브로슈어 표지에 대상 모델이 전부 없으므로 자동 표지 추정으로 태그를 다시 만들지 말고 검수된 manifest.models를 사용한다. 기본 페이지 v3는 기존 청킹 파이프라인으로 재현한다(원본 6종을 data/raw에 준비). 출력이 없거나 별도 새 경로인지 먼저 확인한다.

```bash
python -m brag.ingest.pipeline --config configs/experiments/PUBLIC_v3_page.yaml
python scripts/verify_handoff.py --chunks data/processed/chunks_v3_page.jsonl
```

다른 청킹 고도화도 동일 manifest 6종을 입력으로 사용한다. 팀원의 설정을 extends로 유지하고 data.chunks/index_dir 두 경로만 별도 v3로 바꾼 설정을 만든다. B의 Vector/Hybrid/로컬 재정렬과 C의 생성·API는 동일 Chunk·RetrievalHit 계약과 configs/base.yaml의 공통 ID 매핑을 사용하므로 별도 문서 분기 코드가 필요 없다.

#129+D0는 e50417c의 page_chunks와 기존 build_subchunks 규칙만 분리 재사용했다. facts·D1/D2·관계 검색·MAXIMUM 평가셋을 포함하지 않는다.

```bash
python scripts/public_v3_d0.py --base-chunks data/processed/chunks_sub400o3p_tf_af.jsonl --base-index data/index.sub400o3ptf_af --out <존재하지_않는_D0_청크_출력경로>
# 기존 D0 사본·PDF·재현·벡터 전체 검증 (API 0)
python scripts/public_v3_d0.py --base-chunks data/processed/chunks_sub400o3p_tf_af.jsonl --base-index data/index.sub400o3ptf_af
python scripts/verify_vm_data.py --config configs/experiments/DAY5_v13_bro_v3_d0.yaml --expect-sha 98bd60667e277e12d18eb2d57694824c4ad0a4346965fd018ab3bb5ebbb9acde
```

정상인 D0 색인은 복사해 재사용한다. 이번 API 호출은 0회다. 아래는 기존 색인이 없을 때 B가 실행하는 재현 절차이며 이번에는 실행하지 않았다.
새 색인 경로는 반드시 없거나 비어 있어야 한다. 기본 페이지 v2 색인은 이 PC에 없어 기본 v3 색인·검색·생성까지 완료했다고 주장하지 않는다.
기본 페이지용 신규 임베딩은 14개이며, 반드시 SHA가 맞는 1,108청크의 v2 색인을 공급한 뒤 실행한다. D0의 44개 벡터를 페이지 14개 벡터로 간주하면 안 된다.

```bash
# 기본 경로: B가 제공한 v2 청크(68b2adc8…)와 대응 색인 재사용
python -m brag.retrieve.build_index --config configs/experiments/PUBLIC_v3_page.yaml --reuse-chunks <v2_1108_chunks> --reuse-index <v2_1108_index> --index-dir data/index.v3_page
python scripts/verify_vm_data.py --config configs/experiments/PUBLIC_v3_page.yaml --expect-sha 0bcfee7f14554065624a079bb695cbd34c24bc95c55cef52ce0e1aac47137ebc
# #129 경로: 기존 3,055개만 재사용 + D0 44개 (정상 복사본이 없을 때만)
python -m brag.retrieve.build_index --config configs/experiments/DAY5_v13_bro_v3_d0.yaml --reuse-chunks data/processed/chunks_sub400o3p_tf_af.jsonl --reuse-index data/index.sub400o3ptf_af --index-dir <새_D0_index>
```

향후 Claude D1/D2는 동일 manifest·공식 ID를 사용하고 자신만의 청크/색인 경로를 data에 지정해 연결한다. 해당 작업 경로·브랜치·진행 중 파일은 수정하지 않았다.

## 검증·알려진 위험·검수

- 실제 6개 PDF SHA·크기·쪽수, 기본 페이지 v3의 6문서·1,122쪽 커버 및 기존 DEV30의 근거 31쪽 연결: 기존 verify_handoff 통과.
- D0의 6문서 페이지 커버, 원본 청크 바이트, 모든 벡터 유일성·순서·유한값·차원·SHA·증분 계보·기존 벡터 동일성: 전용 검증기 통과. verify_vm_data 통과.
- verify_handoff의 D0 결과에는 기존 #129 청크 55개의 model_tag_source=document 부분집합 위반이 남는다. 기존 바이트 보존 대상이라 이번 PR에서 고치거나 검증을 완화하지 않았다. 신규 브로슈어 위반은 없다.
- 실제 기본 v3 1,122개와 D0 3,099개 전부의 ID 왕복·근거 ID·PDF 쪽 변환을 오프라인 확인했다(생성 API 아님).
- 신규 ID 왕복·PDF 쪽·근거 본문 비노출·거부 시 retrieved IDs·손상 색인 거부와 기존 API 회귀 테스트를 실행한다.
- 새 생성/임베딩 성능 실험은 하지 않았다. Claude의 기존 공개 DEV30 검색 기록(dev30_base.json / dev30_d0.json)을 재사용: 정답형 27개 Hit@5=.963 양쪽 동일, MRR=.749→.731, D0 상위5에 범위 밖 모델 언급 청크 1건. 이는 새 생성 회귀 검증이나 품질 승인이 아니다.
- **D0는 모델별 사양 오귀속 위험이 확인된 개발 공통 기준선이다. 운영 최종 구성으로 채택하지 않는다.** 문서 단위 모델 태그가 표의 열 관계·공용 셀·각주 조건을 보장하지 않으며 기본 페이지 청킹에도 같은 위험이 있다. 미기재·대시를 미지원으로 추론하지 않는다.
- B 임서현 @lsh0555: configs 변경 이유는 신규 공통 ID와 선택 v3 경로 제공이다. 설정·색인 계보·실제 검색 회귀·기본 v2 색인 확보를 검수하고 승인한다.
- C 최성호 @hodumaru111: API 인용 ID/쪽수·기존 생성 회귀·서비스 로더·배포/롤백 순서를 검수한다. 공용 scripts/tests 변경의 영향 범위는 로컬 재현·검증에 한정된다.

## 승인 후 배포 순서와 롤백 (C 인계 전용, 이번에 실행하지 않음)

PR #76 및 scripts/release_data.sh 원칙: ① 코드·manifest·공통 ID 먼저 ② 대응하는 청크·색인 쌍 ③ verify_vm_data와 health의 SHA/config 확인 ④ 기존 공개 질문 및 신규 인용 형식 확인.
팀 승인·CI 통과와 별도 운영 승인 전 배포하지 않는다. 공식 평가 중 서버 변경·공식 제출은 하지 않는다.
현재 release_data.sh/sync_vm_data.sh는 기본 chunks.jsonl/data/index를 고정 전송하며 BRAG_CONFIG를 바꾸지 않는다. **이 v3 경로에 그대로 실행하지 않는다.**
C가 별도 v3 경로 반입과 설정 전환을 승인한 후 위 순서를 적용한다. 이번 PR은 배포 스크립트나 서버를 변경하지 않는다.
원래 BRAG_CONFIG 및 원래 청크·색인 쌍으로 설정만 되돌리면 롤백된다. 기존 데이터·설정 경로를 보존했으므로 삭제·덮어쓰기가 필요 없다.
등록 자체를 롤백하려면 신규 manifest 2항목과 api.document_ids 2줄을 함께 되돌린다. D1/D2 고도화는 별도 Claude 작업에서 계속 진행 중이다.
