"""[역할 A] PDF -> data/processed/chunks.jsonl (brag.schemas.Chunk)

    python -m brag.ingest.pipeline --config configs/base.yaml

체크리스트
- data/manifest.json 의 sha256 이 실제 파일과 같은지 먼저 검증 (다르면 중단)
- 텍스트·표·각주 추출, 페이지 경계에서 잘린 표 병합
- 절/표 행 단위로 applicable_models 태깅 + model_tag_source 기록
- 대상 10개 외 모델만 해당하는 내용은 제외
- 출력 후 scripts/validate_jsonl.py --type chunk 통과
- 무작위 30개 원문 대조 결과를 docs/DECISIONS.md 에 기록
"""

from __future__ import annotations


def main() -> None:
    raise NotImplementedError("역할 A가 구현")


if __name__ == "__main__":
    main()
