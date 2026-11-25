"""범용 문서 수집·전처리 PoC (Issue #107). 운영 PDF 파이프라인·`brag.schemas` 와 독립이다.

현재 구현: TXT·Markdown·CSV. PDF·DOCX·XLSX·PPTX·HTML 은 감지만 하고 `UNSUPPORTED` 로 기록한다.
이 패키지의 청크는 운영 `Chunk` 계약을 대체하지 않는 임시 실험 구조이며 운영 색인·API 로 보내지 않는다.
"""
