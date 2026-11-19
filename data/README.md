# data/

| 경로 | 커밋 | 내용 |
|---|---|---|
| `manifest.json` | ✅ | 원본 PDF의 URL·버전·sha256·수집 일시 (출처 증빙) |
| `raw/` | ❌ | 공식 PDF 원본. 각자 공식 URL에서 내려받아 넣는다 |
| `processed/` | ❌ | `chunks.jsonl` (원문 텍스트 포함) |
| `index/` | ❌ | Vector·BM25 색인 |

원본을 받은 뒤 `python scripts/make_manifest.py --doc-id <id> --file data/raw/<파일>` 로 해시를 확인한다.
팀원 간 해시가 다르면 다른 파일이다 → 인제스트 전에 반드시 맞춘다.
