# 데이터 계약

정의는 `src/brag/schemas.py` 가 원본이다. 이 문서는 요약이다. 변경 절차는 CONTRIBUTING.md 7절.

```
[A] Chunk ──▶ [B] RetrievalHit ──▶ [C] PipelineResult ──▶ RunRecord ──▶ [A] Grade ──▶ metrics
                                          ▲
                                   [A] EvalItem (질문·정답·근거 페이지)
```

## Chunk (data/processed/chunks.jsonl, 커밋 금지)
| 필드 | 설명 |
|---|---|
| `chunk_id` | `{document_id}:p{page_start:04d}:{seq:04d}` 예) `laser_ko:p0123:0002` |
| `document_id` | `inkjet_ko` / `laser_ko` (manifest와 동일) |
| `document_type` | `inkjet_manual` / `laser_manual` / `faq` |
| `applicable_models` | 대상 10개 코드 중 해당 모델. **문서 계열과 다른 모델이 들어가면 검증 실패** |
| `model_tag_source` | `section`(절의 관련 모델 표기) / `table_row` / `document`(문서 전체) / `manual_fix` |
| `title`, `section` | 문서 제목, 절 제목·번호 |
| `page_start`, `page_end` | PDF 뷰어 페이지 번호 기준 (manifest의 `page_citation_rule`) |
| `source_url`, `version`, `collected_at` | 출처 |
| `chunk_type` | `text` / `procedure` / `table` / `table_row` / `footnote` |
| `text` | 본문 (색인용, 로그에 복사 금지) |

## EvalItem (eval/*.jsonl)
`qid`, `question`, `category`(spec/howto/disambiguation/compound/no_evidence), `target_models`, `answerable`, `gold_answer`, `key_facts`(채점용 핵심 사실), `gold_evidence`([{document_id, page}]), `source`(public/team), `author`
- 정답 근거는 **페이지 단위**: 청킹을 바꿔도 평가셋이 유지된다. 검색된 청크의 페이지 범위에 정답 페이지가 들어 있으면 Hit.

## RetrievalHit
`chunk_id`, `rank`(1부터), `score`, `document_id`, `page_start`, `page_end`, `applicable_models` — 본문 없음.
단계(`vector`/`bm25`/`hybrid`/`rerank`)별로 `PipelineResult.retrieval[stage]` 에 저장한다. 최종 순위는 rerank > hybrid > vector 순으로 존재하는 것.

## PipelineResult / RunRecord
| 필드 | 설명 |
|---|---|
| `status` | `answered` / `insufficient_evidence`(정상 거부) / `retrieval_error` / `generation_error` / `timeout` |
| `answer`, `citations` | 답변, 인용한 chunk_id |
| `retrieval` | 단계별 후보·순위·점수 |
| `llm_calls` | 과금 호출 전부(재시도 포함): 모델, 용도, 입력/출력 토큰, 비용, 지연, attempt, cached, 실측/추정 |
| `detected_models`, `rewritten_query`, `cache_hit` | 정규화된 모델, 리라이트 결과, 캐시 적중 여부(미사용 시 null) |
| `error_stage`, `error_message` | 실패 단계와 원인 |
| RunRecord 추가 | `run_id`, `qid`, `config_name`, `git_sha`, `started_at`, `latency_ms`(요청 시작~최종 응답), `retries` |

## Grade (runs/<id>/grades.jsonl)
`answer_score`(0~1, key_facts 충족 비율), `evidence_score`(0~1, 인용이 주장·모델·조건을 지지하는가), `grader`, `note`
- 거부·오류 문항은 채점하지 않아도 된다 (지표 계산에서 자동 처리).
