"""시험 전용 가짜 cross-encoder(모델 아님): 질문·청크 토큰 겹침으로 점수를 매겨 통합(훅·인용·순서 전달)만 점검한다. 재정렬 '효과'는 측정하지 않는다.
실제 모델은 sentence-transformers + BAAI/bge-reranker-v2-m3 로컬 캐시가 필요(미설치 환경에서 mock/오프라인 검증용)."""

import os
import re

from brag.retrieve import cross_rerank as CR

_TOK = re.compile(r"[0-9A-Za-z가-힣.%]+")


class FakeModel:
    def predict(self, pairs, batch_size=8, show_progress_bar=False):
        out = []
        for q, t in pairs:
            qt = {x.lower() for x in _TOK.findall(q) if len(x) >= 2}
            tt = {x.lower() for x in _TOK.findall(t)}
            out.append(len(qt & tt) / (len(qt) or 1))
        return out


class FakeCrossEncoderReranker(CR.CrossEncoderReranker):
    def __init__(
        self,
        model,
        *,
        candidate_k,
        max_chars,
        batch_size=8,
        device="cpu",
        max_length=512,
        search_weight=0.0,
        cache_dir=None,
    ):
        if candidate_k < 1 or max_chars < 1 or batch_size < 1:
            raise ValueError("local_rerank candidates·max_chars·batch_size 는 1 이상이어야 합니다")
        self.candidate_k, self.max_chars, self.batch_size, self.search_weight = (
            candidate_k,
            max_chars,
            batch_size,
            search_weight,
        )
        self.model = FakeModel()

    def rerank(self, question, chunks):
        if os.environ.get("AF_FAKE_RR_FAIL") == "1":  # 실패 주입(명시적 중단 시험용)
            raise RuntimeError("injected rerank failure")
        return super().rerank(question, chunks)
