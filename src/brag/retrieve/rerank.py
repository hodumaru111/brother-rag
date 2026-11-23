"""Hybrid 후보에서 질문의 명시적 사양 표현을 우선하는 규칙 기반 재정렬.

기존 검색 결과의 점수를 유지하며, 질문의 연속된 명사 표현이 청크 본문에
그대로 나타나면 설정된 가산점만 더한다. 추가 모델이나 API 호출은 없다.
"""

from __future__ import annotations

import re

from brag.retrieve.hybrid import HybridRetriever
from brag.retrieve.hybrid import build_retriever as build_hybrid_retriever
from brag.schemas import Chunk, RetrievalHit, Stage

_WORD = r"[가-힣A-Za-z0-9]"
_NON_WORD = r"[^가-힣A-Za-z0-9]"
# 청크 원문에는 조사 앞 공백이 없는 표현이 많다. 단어 경계 또는 이 조사 뒤의
# 단어 경계만 허용해 '보관 온도는'을 살리고 '보관 온도계'는 제외한다.
_PARTICLES = (
    "으로",
    "에서",
    "에게",
    "까지",
    "부터",
    "보다",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "의",
    "에",
    "로",
    "도",
    "만",
)


def _contains_phrase(text: str, phrase: str) -> bool:
    ending = "|".join(_PARTICLES)
    pattern = rf"(?<!{_WORD}){re.escape(phrase)}(?=(?:{ending})(?!{_WORD})|{_NON_WORD}|$)"
    return re.search(pattern, text) is not None


class RuleReranker:
    def __init__(
        self,
        hybrid: HybridRetriever,
        chunks: list[Chunk],
        *,
        candidate_k: int,
        phrase_bonus: float,
        section_bonus: float = 0.0,
        quantity_bonus: float = 0.0,
    ) -> None:
        if candidate_k < 1 or min(phrase_bonus, section_bonus, quantity_bonus) < 0:
            raise ValueError("rerank candidate_k 는 양수, 가산점은 0 이상이어야 합니다")
        self.hybrid = hybrid
        self.chunks = {chunk.chunk_id: chunk for chunk in chunks}
        self.candidate_k = candidate_k
        self.phrase_bonus = phrase_bonus
        self.section_bonus = section_bonus
        self.quantity_bonus = quantity_bonus

    def _phrases(self, query: str) -> set[str]:
        """질문의 연속된 일반·고유 명사 두 개로 이루어진 표현을 추출한다."""
        phrases: set[str] = set()
        previous: str | None = None
        for token in self.hybrid.bm25.kiwi.tokenize(query):
            if token.tag in {"NNG", "NNP"}:
                if previous is not None:
                    phrases.add(f"{previous} {token.form}".lower())
                previous = token.form
            else:
                previous = None
        return phrases

    def rerank(self, query: str, hits: list[RetrievalHit], top_k: int) -> list[RetrievalHit]:
        phrases = self._phrases(query)
        # 뒤따르는 조치를 묻는 질문에는 같은 절의 절차를, 개수를 묻는 질문에는
        # 질문에 나온 단위 옆에 수치가 명시된 근거를 우대한다.
        temporal = any(word in query for word in ("뒤", "후", "다음"))
        unit_match = re.search(r"([가-힣A-Za-z]+)\s+수(?:는|가|를|의|\s|\?|$)", query)
        quantity_pattern = (
            re.compile(
                r"\d[\d,.]*\s*"
                + re.escape(unit_match.group(1))
                + r"(?:은|는|이|가|을|를|에|에서|마다|까지|\b|\s|$)"
            )
            if unit_match
            else None
        )
        scored: list[tuple[float, RetrievalHit]] = []
        for hit in hits:
            chunk = self.chunks.get(hit.chunk_id)
            if chunk is None:
                raise ValueError(f"재정렬 후보 청크를 찾을 수 없습니다: {hit.chunk_id}")
            body = " ".join(chunk.text.lower().split())
            bonus = (
                self.phrase_bonus
                if any(_contains_phrase(body, phrase) for phrase in phrases)
                else 0.0
            )
            section = " ".join((chunk.section or "").lower().split())
            if temporal and any(_contains_phrase(section, phrase) for phrase in phrases):
                bonus += self.section_bonus
            if quantity_pattern is not None and quantity_pattern.search(body):
                bonus += self.quantity_bonus
            scored.append((hit.score + bonus, hit))

        # 동점일 때는 이전 검색 순위를 유지한다.
        scored.sort(key=lambda pair: (-pair[0], pair[1].rank))
        return [
            hit.model_copy(update={"rank": rank, "score": score})
            for rank, (score, hit) in enumerate(scored[:top_k], start=1)
        ]

    def search_stages(
        self, query: str, models: list[str], top_k: int
    ) -> dict[Stage, list[RetrievalHit]]:
        stages = self.hybrid.search_stages(query, models, max(top_k, self.candidate_k))
        stages[Stage.RERANK] = self.rerank(query, stages[Stage.HYBRID], top_k)
        return stages

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        return self.search_stages(query, models, top_k)[Stage.RERANK]


def build_retriever(cfg: dict) -> RuleReranker:
    """서버가 factory 경로로 불러오는 검색기 생성 함수."""
    hybrid = build_hybrid_retriever(cfg)
    settings = cfg["retrieval"]["rerank"]
    return RuleReranker(
        hybrid,
        hybrid.bm25.chunks,
        candidate_k=int(settings["candidate_k"]),
        phrase_bonus=float(settings["phrase_bonus"]),
        section_bonus=float(settings.get("section_bonus", 0.0)),
        quantity_bonus=float(settings.get("quantity_bonus", 0.0)),
    )
