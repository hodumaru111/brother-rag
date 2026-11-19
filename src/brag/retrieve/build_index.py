"""[역할 B] chunks.jsonl -> data/index/ (Vector, BM25)

    python -m brag.retrieve.build_index --config configs/base.yaml

인덱스와 함께 임베딩 모델명·버전·청크 파일 sha256 을 index_meta.json 에 저장해 재현 가능하게 한다.
"""

from __future__ import annotations


def main() -> None:
    raise NotImplementedError("역할 B가 구현")


if __name__ == "__main__":
    main()
