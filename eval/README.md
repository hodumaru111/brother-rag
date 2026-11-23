# eval/

- `dev_public.jsonl` — 교수자 제공 공개 개발 질문 10개 (정답·근거 페이지는 팀이 확인해 기입) **현재 저장소에 없음**(입수 경로 미확인, `docs/EVAL_OPERATIONS.md` §1)
- `dev_team.jsonl` — 팀 자체 평가셋 40~60문항. **비공개 100문항과 같은 유형 비율**로 만든다
  (spec 25% / howto 25% / disambiguation 20% / compound 20% / no_evidence 10%)
- `dev_template.jsonl` — 형식 예시
- 정답 근거 자동 대조 도구: `scripts/check_evidence.py` (후보 수준의 PDF 텍스트 대조, 정답 판정 아님. `docs/EVIDENCE_CHECK.md`)
- `memory/scenarios.jsonl` — Memory 다턴 평가 시나리오 (`EvalItem` 아님, 시연용 `/chat` 대상, 미실행. `docs/MEMORY_EVAL.md`)

규칙
1. 정답 근거는 `document_id + page`로 적는다 (청킹이 바뀌어도 평가셋 유지).
2. 문항 작성자와 채점자를 다르게 한다 (A가 쓰면 B 또는 C가 검수).
3. 결과가 나쁘다고 평가셋 정답을 고치지 않는다. 정답 오류 수정은 별도 PR + 사유 기록.
4. 비공개 100문항·정답표는 절대 이 폴더나 저장소 어디에도 넣지 않는다.
5. 유사 모델 구분 문항은 '같은 PDF의 다른 모델'을 일부러 섞어 만든다 (교차 인용 탐지용).
