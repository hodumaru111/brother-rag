## 무엇을 / 왜
<!-- 한두 줄. 관련 이슈: Closes #번호 -->

## 변경 유형
- [ ] feat  - [ ] fix  - [ ] exp(실험)  - [ ] data  - [ ] docs  - [ ] **schema-change (3명 승인 필요)**

## 어떻게 확인했나 (재현 명령)
```bash
# 리뷰어가 그대로 복사해 실행할 수 있게
```

## 지표 변화 (검색·생성·설정을 바꿨다면 필수)
| run_id | config | AnsAcc | EvAcc | Hit@5 | Abst | P95ms | tok/q | $/q |
|---|---|---|---|---|---|---|---|---|
| 기준 |  |  |  |  |  |  |  |  |
| 이번 |  |  |  |  |  |  |  |  |

<!-- 나빠진 문항이 있으면 qid와 원인 한 줄씩 -->

## 체크리스트
- [ ] `make check` 통과 (lint · test · 금지 파일 · 스키마)
- [ ] PDF·청크·색인·.env·비공개 문항 없음
- [ ] 특정 qid·특정 질문 문구에 맞춘 하드코딩 없음
- [ ] 새 의존성은 pyproject.toml 에 버전 고정
- [ ] 실험이면 docs/EXPERIMENTS.md 에 행 추가
- [ ] 리뷰어(CODEOWNERS) 지정
