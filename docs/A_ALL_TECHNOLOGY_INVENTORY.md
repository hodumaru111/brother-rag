# A 전체 누적 기술 인벤토리 (11/19~11/27)

작성: 11/27, 기존 기록(Git·PR 본문·로컬 worktree·`.cache` 보고서·실행 기록) 조사 결과만 정리했다. 신규 실험·API 호출·임베딩 없음. 구현하지 않은 것을 구현 완료로 쓰지 않았고, 기록이 없으면 "기록 없음"으로 적었다. 모든 점수는 내부 대리이며 공식 점수가 아니다(채점기·평가셋·구성이 서로 다르면 직접 비교하지 않는다).
A = 전예진(`wjs0951467-wq`), B = 임서현(`lsh0555`), C = 최성호(`hodumaru111`). **A 가 만든 것만** 넣었고 C·B 가 만든 기능(doc_coverage·sub400o3p·extra_rows·context_select·adaptive_k·local_rerank·프롬프트 v8~v16·328 적용 모델 사실 청크 등)은 평가·분석 기여만 적는다.
경로 약어: `W:<이름>` = `C:\dev\<이름>`(로컬 worktree). `.cache`·`ultx/`는 gitignore/미커밋이라 Git 에 없다(커밋 SHA 없음 → 기준 SHA 만).

## 상태 분류 (이 문서·매트릭스 공통)
1 검증 완료 — 기존 결과 보존 / 2 유망 후보 — 추가 평가 대상 / 3 로컬 실패 — 수정 전 API 평가 금지 / 4 실측 실패(또는 이득 미확인 보류) — 동일 조합 재실행 금지 / 5 미개발·미완료 — A 후속

## 1. 데이터·청킹·관계 기반

| ID | 기술(A 구현) | 코드·PR·보고서 | 기준선 · 평가셋 · 방식 | 핵심 수치(출처) | 독립 실행 | 상태 | 현 운영(v13/k5_mx) 호환 · 비고 |
|---|---|---|---|---|---|---|---|
| D-1 | b2-chunk D1/D1b/D1c/D2/D2b/D2c(사양표 H1 구조·부모-자식) | `W:brag-a-b2-chunk-optimization` `.cache/b2-chunk-optimization/{D*,reports}` (미커밋, 기준 `c6482ed`), PR 없음 | D0 · 185문항 개발 검증셋(승인 불명 문항 포함) · BM25(Ph1)·Hybrid(Ph2, API $0.027)·20문항 replay(Ph3) | BM25 Hit@5 144→154(D1)/156(D2); Hybrid R Hit@5 152→161/163; Ph3 Answer .875→.903, 입력 −5.5%, TG-11 회귀 (`reports/PHASE3_B2_PILOT_RESULTS.md`) | Ph3 1회 | 1(보존·조건부 보류) | 낮음: D0 1,108청크 기반(현 3,055/3,299와 SHA·ID 다름), 리랭커 하 효과 기록 없음. Day-5 D1 로 대체됨 |
| D-2 | AF-02v2 PDF 검증 원자 사양 청크(217) + AF-07b/c/d(검색/생성 텍스트 분리·부모 백스톱) | `.cache/b2-chunk-optimization/af/**`, `AF_ULTIMATE_TECHNIQUE_INVENTORY.md`, 미추적 `af_pkg` | D0·D2c · DEV40(DEV30+ADD10 draft) · 실제 생성 1회(A 잠정 AI 채점) | AF-07d Answer .940 / Evidence .878 / 4,898 tok/q(`af_grade/summary.json`); BM25 Hit@8 172, 컨텍스트 −19% | 1(A)+1(B) | 1(AF 스택의 BASE, 운영 미채택) | 낮음: 쪽 단위 1,325청크, 현 데이터와 불일치. 부모 백스톱은 오프라인만 구현 |
| D-3 | AF-05 폰트·해시 기호 복원 | `.cache/.../af/p2/af05.py` | D0·PR #91 | 단독 Answer 91.67, Hit@5 86.11 | 1 | 4(단독 실패, 기호 매핑만 AF-07d 에 포함) | 검색 텍스트 변경 시 색인 영향 큼 |
| D-4 | AF-04 관계(955→958) · #127 표 헤더 오귀속·각주 관계 수정 | PR #127 MERGED `a8b882c`; `af_ultimate/{relidx,tablefacts_af}.py` | — · 데이터 검증 | 누락 3관계 복구, 헤더 8개 수정, B APPROVED | 해당 없음 | 1(데이터) / 효과 미측정 | 수정 입력 8개는 재임베딩 대상(미실행) |
| D-5 | 각주 sidecar(페이지 간 사양표·각주 연결 20건) | PR #105 MERGED `ff5ab4a`; `data/footnote_links.jsonl`, `docs/FOOTNOTE_LINKS.md` | 데이터 검증(PDF 대조) | 연결 20, VERIFIED 20 | 해당 없음 | 1(데이터, **검색 미연결**) | 1,108청크 SHA 에 묶임 — Day-5 청크에는 재검증 전 사용 불가 |
| D-6 | Day-5 PUBLIC-v3 공통 브로슈어 데이터(D0) | PR #132 MERGED `226a3a5`; `docs/PUBLIC_V3_HANDOFF.md` | — | D0 청크 3,099 SHA `98bd6066…` | — | 1 | main 반영. D0 는 모델 오귀속 위험(문서 명시) |
| D-7 | Day-5 D1 관계 보존 청킹 + facts 180(셀 복원) | PR #133 OPEN `W:brag-a-day5-prtr` `d3d977c`; `docs/DAY5_PR_TABLERAG_FINAL.md` | D0 · MAX30·DEV30 · 의미 채점 1회 + B 검색·생성 2회 | 의미 채점 MAX30 D0 70.1/D1 73.2/D2 73.9/D3 76.9; B: D1 브로슈어 Hit@5 .964, dev112 손실 0, 생성 2회 최저 88.4/DEV30 96.7 | A 1회, **B 2회** | 1(D1 은 B 가 "오늘 반영 가능 안전"으로 평가) | 청크·색인만 교체, 코드 의존 없음 |
| D-8 | D2 관계 검색(prepend / after3) · D3 교차 문서 연결 | `exp_day5/relation_retrieval.py`(#133) | D1 · B 검색(DEV30/dev112/MAX30)·생성 2회 | prepend/D3: dev112 Hit@5 .814→.670(14문항 밀림); after3: 2문항, 브로슈어 최저 92.5(B), DEV30 91.6 | B 2회 | after3=2(유망), prepend/D3=4(기존 문항 손상) | `exp_day5` 모듈 + facts 반입 필요(서버 배포 미정). 11/27 정정: 의미 채점 순위는 D0<D1<D2<D3 |
| D-9 | 모델 태깅 최적화 / D3(태그+청킹 결합) | `C:\dev\brag-tagging-trial-v1`(작성자 불명) | — | Trial v1 453쪽 태그 변경, 평가 없음 | 0 | 5(A 구현 기록 없음) | — |

## 2. 검색·근거 조립 (AF Ultimate 외 포함)

| ID | 기술 | 코드·PR·보고서 | 기준선 · 평가셋 · 방식 | 핵심 수치 | 독립 실행 | 상태 | 호환·비고 |
|---|---|---|---|---|---|---|---|
| S-1 | F08 각주·F09 관계 확장·F11 절차 연속 | `af_ultimate/assembler.py`(main, PR #125) | AF-07d · 185문항 오프라인 | +23/+47/+140 tok(추정), 단독 실측 없음(ACC/BAL 번들만) | 0 | 5(효과 미검증) | AF 원자·relations 색인 필요 → 현 데이터 이식 안 됨 |
| S-2 | F10 중복·부모 복원 | 같음 | 185문항 오프라인 | −3.0% tok, 손실 0 | 0 | 1(오프라인) | 원자 의존. 같은 모듈의 C2 겹친 줄 제거만 현 데이터에서 동작 |
| S-3 | F12 동적 컨텍스트(ACC/BAL/LITE) · F13 충족 검증 | 같음; `2dcb0f2` 진단 로그 | 185문항 오프라인 | 확신 기반 −14% tok 회귀 0; v1 순위 절단은 Hit −7로 **폐기** | 0 | 1(AF 스택) / **3(현재 D1·v13 스택 이식: F12 확신 0/30 → 컨텍스트 불변, `exp_day5/lite_offline.py`)** | 과적합 가능(185문항로 규칙 조정), 리랭커 결합 후 재측정 필요(B) |
| S-4 | F14/F14Q 근거 보존 | `W:brag-a-evidence-preservation` `3d4bdfb`; PR #125 포함 | LITE · DEV30 27문항 오프라인 | Hit/Full 23→25, 회귀 0 | 0 | 5(QSG 정답 문항이 없어 위험 미측정 → 추천 제외) | 기본 OFF |
| S-5 | FST 구조 단위 · U1/SEL(줄 선택 `protect_steps`) | `af_ultimate/{structure,ctx121}.py` | LITE·BAL · DEV40 | U1-LITE-SEL A .935/.903, 3,658 tok(A); B 96.7/95.8, 3,401 | A 1 + B 1 | U1=1(부분 성공), FST=5(미검증) | 줄 선택은 잔여 회귀 1문항 |
| S-6 | AF-ULT-ACC/BAL/LITE | PR #123 OPEN/#125 MERGED `09e8969`; `af_grade/summary.json` | AF-07d · DEV40 400건 | A: BAL .967/.887/4,345, LITE .954/.906/3,912; B: ACC 97.9/97.7/4,383. **토큰이 운영 k5_mx 대비 +52~69%** | A 1 + B 1 | 1(AF 스택 조건부 성공, **운영 보류**) | 런타임 몽키패치·동시 요청 공유 상태 등 운영 장애(문서 §8) |
| S-7 | C0/C1/C2/C1C2(#121 통합) | PR #123 `d5ca3c5` | C0 · DEV40 | C1 .863/.806, C1C2 .847/.827 vs C0 .891/.859; C2 .920/.831 + False Answer 1 | A 1 + B 1 | C1·C1C2=4, C2=1(보류) | C2 의 F12/F10 조각 ID 이식 미구현 |
| S-8 | R 계열(로컬 리랭커 결합) · R3-ADAPT 적응형 K · θ=0.6 | PR #125, `fix/A-adaptive-k-audit` `eab1cdc` | R0-K5MX · DEV40 · B 실측 | B: R2-TOP10 93.4/93.2/3,970, R3-ADAPT 88.0/89.8/3,200(부당 거부 2); 오프라인 −32.6% ctx | B 1(A 실행 없음: torch DLL 차단) | 1(결과 보존, 미채택) | 리랭커·F12 결합 효과 미측정 |
| S-9 | RW0 재작성 effort none | `live.py` 팔 정의 | — | 재작성 출력 245 vs 48 tok(실측 분석), 정확도 기록 없음 | 0 | 5(계획만) | S-10(S2) 실패와 연관, 측정 필요 |
| S-10 | 선택적 질문 분해 생략 S2 · B2+X5 · Compact Meta · 초안 검증 · lean v15/v16(D1 위) | PR #134 CLOSED `W:brag-a-day5-final-integration` `26982c1`/`5156576`, `docs/DAY5_FINAL_INTEGRATION.md` | S0 v13(MAX30 73.25, 134,296 tok) · MAX30 + MIX2 39 | S2 68.38(토큰 −7.1%, 부당 거부 2→4); B2+X5 70.51(−15%); Compact Meta 46.2/59.7; 초안 검증 토큰 +67% | 2(후보)/1(S0) | 4 | **재실행 금지**(보고서 권고: S0 유지) |
| S-11 | Adaptive/Coverage-aware Selection(ACE-2) | `W:brag-a-ultimate-x` `docs/ultimate_x/ACE_RAG_FINAL.md`, `ultx/ace.py` | ACC 컨텍스트 90문항 오프라인 | 무손실은 −5.4%뿐, fallback 47%, 실평가 없음 | 0 | 4(미채택) | ACE-3/4/5 는 5(미구현). 'ACE' 풀네임 기록 없음 |

## 3. 생성·프롬프트·후처리

| ID | 기술 | 코드·PR·보고서 | 기준선 · 평가셋 · 방식 | 핵심 수치 | 독립 실행 | 상태 | 비고 |
|---|---|---|---|---|---|---|---|
| G-1 | PR #88 사양 질문 직접 근거 우선 인용(v5_spec) | PR #88 MERGED `11a0030` | v5 · 18문항 replay | Answer 88.89=88.89, 토큰 +3.65%, 개선 0·악화 0 | 1 | 4(효과 없음; 규칙은 C 가 v8 규칙 12 로 흡수) | v9 는 C 측정에서 미채택 |
| G-2 | X1~X11(`ultx/`, `W:brag-a-ultimate-x`, 정본 `docs/ultimate_x/ULTIMATE_X_FINAL.md`) | 미커밋 | 상이(DEV27·MIX2·dev112 20문항 등) | X1 c20 채택(Context Hit 27/27, 성공); X2 Qwen 리랭크 이득 없음; X3 evidence.select 회귀·protect 복구 0/12(폐기); X4 확정 판정 0건(미검증); X5 B2 결합 74.5 vs 76.6(−2.1); X6 −4.3(충돌); X7 통합 시험 통과(−6.4% tok 추정); X8 200문항 2회 **계획만**; X9 70.0 vs 71.0(+3.1% tok); X11 ACC127+B2 76.6 | 1~2 | X1=1, X7=1, X2·X3·X5·X6·X9=4, X4=5, X8=5 | X10(`W:brag-a-generation-opt`)은 서술 보고서 없음(코드·세션만) — B2 프롬프트만 최종 실행 |
| G-3 | v14_b2(Codex B2 규칙 통합) | PR #130 CLOSED `2637c86`, `docs/V14_B2_INTEGRATION.md` | #129 v13 · V6 대표 10문항×2 | 53.0 → 46.0(Answer 50→40), 토큰 동일 | 2 | 4 | 표본 10문항 |
| G-4 | ESG attach(각주·기준 덧붙임 + 범례 쪽 인용) | `exp_day5/suff_gen.py`(`5cf42b4`) → 운영 옵션 `optimization.footnote_attach` + `api.companion_footnotes`(#135) | 기존 응답 재생 · 74문항 | E +0.022(악화 0), 호출·토큰 0; API 변환 후 유지(MAX30 +0.054, B +0.036) | 짝지은 재생 | 1 | 동반 근거 원문 관계 검증 6종 단위 시험 |
| G-5 | ESG checklist·repair | 같음 | 3세트 | 개발셋 MAX30 +0.076, 보류 −0.030, 토큰 +4~9% | 2(MAX30·B), 1(DEV30) | 4(보류, 재실행 금지) | 단독 효과 분리 불가 |
| G-6 | ESG subq(하위 질문을 생성 체크리스트로 재사용) | 같음(기본 OFF) | 미실행 | — | 0 | 5(미평가) | 지시에 따라 큐 2 미실행 |
| G-7 | 결정론 추론 엔진(3상태 filter/lookup/compare, fallback) | `src/brag/reason/engine.py,hook.py`(#135), 옵션 `optimization.reasoning` | BASE v13 · MAX30(2)·보류 C(2) | MAX30 79.1→81.4(+attach 83.1), 부당 거부 1.0→0.0, 입력 +2%; C 94.5→97.8; 적용률 MAX30 37%·DEV30 0% | 2 | 2(유망: 개발 6문항 열람 편향, C 는 천장) | 브로슈어 사실 한정, 절차형·교차 문서·단순 조회 fallback |
| G-8 | 겹친 줄 제거(text 청크만) | `src/brag/reason/dedupe.py`, 옵션 `optimization.dedupe_overlap` | v16 프롬프트 대비 · MAX30·C 1회 | 전 줄 적용은 사양 행 각주 삭제로 하락; text 만도 Answer .843→.789(MAX30), .938→.896(C), 토큰 −3.8% | 1 | 4(이득 미확인) → `HANDOFF_F3` 로 분리 대조(G2) | |
| G-9 | v16 프롬프트 + 다음 조각 2(보충 칸 8x300 유지) | `SUFF_p.yaml` | v13 D3 · MAX30·C 1회 | 토큰 −8.5%, Answer .843 vs .826(MAX30) | 1 | 2(유망) | lean v16 전체(보충 칸 4x200)는 4: MAX30C Answer .948→.594 |
| G-10 | 최종 후보 F1(prepend)/F2(after3) = G-4+G-7+G-8+G-9(+after3) | `HANDOFF_F1/F2.yaml`(#135) | BASE v13 · MAX30(2)·C(2)·DEV30(1) | MAX30 F2 85.9 vs 79.1(토큰 −11%), C 98.5 vs 94.5(−21%), DEV30 90.0 vs 86.7(−18%) | 2/2/1 | 2(유망: 구성 요소 기여 미분리) | #129 운영 DEV30 94.1 보다는 낮음(D3 효과) |

## 4. 진단·분석 도구 (기술 선별에 쓴 것)

`exp_day5/{evidence_matrix,gen_triage}.py`(#133, 근거 매트릭스·실패 분류), `exp_day5/{suff_audit,llm_grade,suff_funnel,oracle,suff_compare,final_table,api_replay,lite_offline,reason_coverage,reason_report,handoff_eval}.py`(#135), `af_ultimate/{llmops_audit,k_audit,e_trace,trace_pkg_audit}.py`, 실행 전후 비교 #64(`6d6918c`), Evaluation Lab #128(OPEN). 진단 결론: 필수 사실의 98%가 최종 컨텍스트에 있으나 생성이 누락(MAX30), 추론용 은행에서는 정답 쪽 검색 확보율 .60 → 생성 문제만으로 설명하지 않는다(`DAY5_SUFFICIENCY_ROOT_CAUSE.md`).
오차 주의: 11/24 DEV40 A/B(#88 계열, `C:\dev\brother-rag\.cache\pr88-v7-full-pipeline-20261124\dev40.jsonl`)는 DEV30+공개 DEV10 이고, `brag-a-dev40` 의 DEV40 후보(DEV30+신규 10)와 **다른 파일**이다.

## 5. 데이터 패키지·평가셋 (재생성·중복 압축 없이 기존 경로·SHA 연결)

| 자산 | 경로 | SHA256 / 상태 |
|---|---|---|
| Day-5 팀 데이터 패키지(D0·D1 청크·색인·facts 180) | `C:\dev\brag-a-day5-prtr\.cache\day5\handoff\BROTHER_RAG_DAY5_PRTR_TEAM_DATA.zip` | `d74f8bc6d684da6b031312ce7d92ddea18edd9f9db4fd088aab885b8a98beb6b` (재배포 금지, Git 제외) |
| D1 청크 3,299 / D0 3,099 / facts 180 / #129 3,055 | 패키지 안 `data/processed/…`, `.cache/day5/build/facts.jsonl` | `d36f9127…` / `98bd6066…` / `a8fa1439…` / `556be51c…` (전체 SHA 는 패키지 `SHA256SUMS.txt`) |
| 공식 PDF 6종 | `data/manifest.json`(main) | 설명서 `8887de50…`·`b53fe978…`, QSG `9c48b9b7…`·`46ae3f93…`, 브로슈어 `9e91abc9…`·`74f6a2f8…` |
| #135 인계 설정·평가셋 SHA | `docs/DAY5_SUFFICIENCY_HANDOFF_SHA256.txt` | `handoff_eval check` 가 검증 |
| 평가셋 | `eval/dev_team.jsonl`(30, `ac2e9ef1…`), `eval/dev_public.jsonl`(10), `eval/day5_dev_v3.jsonl`(MAX30, `83309985…`, #133 브랜치), `docs/DAY5_MAX30B_HELDOUT.jsonl`(14)·`docs/DAY5_MAX30C_HELDOUT.jsonl`(8) | **독립 교차 검수가 완결된 평가셋은 없다.** FIX-091~100(근거 없음 10문항)만 팀 합의(문서 동결). 전 평가셋 DRAFT/미승인 |

## 6. 기록 모순·미확인 (인계 시 알아 둘 것)
1. PR #125 는 본문에 "병합 대상 아님"이라 쓰였는데 실제 MERGED(`09e8969`, 병합 주체 확인 못 함). #123 은 OPEN.
2. AF 후보 순위가 채점자별로 다르다(A: BAL 1위, B: ACC 1위·BAL 4위). 같은 팔의 A·B 점수·토큰이 다르다 → 직접 비교 금지.
3. `AF_ULTIMATE_CROSS_VALIDATION.md` §4-1 은 낡았다(400건 모두 채점 완료인데 "채점 전"으로 남음). 185문항 수치는 승인 불명 문항을 포함해 "선정 근거에서 제외"로 정정됐는데 다른 보고서는 계속 사용한다.
4. D0~AF-07c DEV40 Answer(90.83~95.00)는 "사용자 전달 기록"이며 원 채점 파일을 확인하지 못했다. A 재측정 AF-07d 는 .940(원 95.00).
5. 'B2' 이름 충돌(C 의 #110 저비용 구성 vs Codex B2 프롬프트), 'af' 접미사 충돌(`chunks_sub400o3p_tf_af` 의 af = C 의 적용 모델 사실 328건 ≠ A 의 Accuracy-First). 328건은 A 가 만든 것이 아니다.
6. 로컬 리랭커(bge)는 A PC 에서 torch DLL 차단으로 R 계열을 A 가 실행하지 못했고(B 실측), Day-5 실험은 별도 환경에서 실행했다.
7. B 의 V2 3팔(대조·FST·RW0) DEV40 독립 2회 결과, X10 서술 보고서, X8 200문항 결과, 태깅 Trial 작성자·평가는 기록을 찾지 못했다.
8. 기록이 있어도 `.cache`·미커밋이라 Git 으로 복원되지 않는 항목이 많다(AF Phase1·2 코드 `af_pkg` 미추적 등). 보존하려면 로컬 폴더를 그대로 두거나 별도 백업이 필요하다.
