"""로컬 cross-encoder 재정렬 (optimization.local_rerank, 기본 꺼짐).

Hybrid 후보 candidates 개를 (질문, 청크 본문) 쌍으로 로컬 모델에 넣어 관련도 점수를 매기고 높은 순서로
다시 줄 세운다. LLM 호출이 없어 평가 토큰이 늘지 않는다. 모델은 서버를 켤 때 한 번 불러온다
(파이프라인 안에서 인터넷 호출 금지: 모델 파일은 미리 받아 둔 로컬 캐시에서만 읽는다).
"""

from __future__ import annotations

from typing import Any

from brag.schemas import Chunk


class CrossEncoderReranker:
    def __init__(
        self,
        model: str,
        *,
        candidate_k: int,
        max_chars: int,
        batch_size: int = 8,
        device: str = "cpu",
        max_length: int = 512,
    ) -> None:
        if candidate_k < 1 or max_chars < 1 or batch_size < 1:
            raise ValueError("local_rerank candidates·max_chars·batch_size 는 1 이상이어야 합니다")
        self.candidate_k = candidate_k
        self.max_chars = max_chars
        self.batch_size = batch_size
        try:
            from sentence_transformers import CrossEncoder
        except ImportError as e:  # 선택 의존성 (rerank 그룹)
            raise RuntimeError(
                "optimization.local_rerank 에는 sentence-transformers 가 필요합니다 (pip install -e .[rerank])"
            ) from e
        # local_files_only: 실행 중 모델 내려받기(외부 호출)를 막는다. 캐시에 없으면 시작할 때 실패
        self.model: Any = CrossEncoder(
            model, device=device, max_length=max_length, local_files_only=True
        )

    def rerank(self, question: str, chunks: list[Chunk]) -> list[Chunk]:
        """관련도 높은 순서로 정렬한 청크. 점수가 같으면 원래(검색) 순서를 지킨다."""
        if len(chunks) < 2:
            return list(chunks)
        pairs = [(question, c.text[: self.max_chars]) for c in chunks]
        scores = self.model.predict(pairs, batch_size=self.batch_size, show_progress_bar=False)
        order = sorted(range(len(chunks)), key=lambda i: (-float(scores[i]), i))
        return [chunks[i] for i in order]
