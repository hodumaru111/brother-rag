"""실제 B2 RagPipeline 에 조립기를 연결하는 런타임 훅 (B/C 운영 코드는 수정하지 않고 런타임 패치만 사용).
 - RagPipeline._search_queries 를 감싸 병합 검색 후보(최종 단계 hits)를 기록하고,
 - brag.pipeline.generate_answer 를 감싸 생성 직전에 컨텍스트(chunks)를 조립한 결과로 교체한다.
인용은 조립된 단위의 chunk_id 를 그대로 쓴다(근거 전용 단위는 출처 쪽·원본 ID 를 갖는다). 평가셋 정보는 사용하지 않는다."""

from __future__ import annotations

import contextlib

from .assembler import Assembler
from .citation import AnchorIndex, finalize


class Recorder:
    def __init__(self):
        self.last_ids: list[str] = []
        self.last_models: list[str] = []
        self.assembled = None
        self.citation_map: list = []


@contextlib.contextmanager
def installed(assembler: Assembler, enabled: bool = True):
    import brag.pipeline as PL

    rec = Recorder()
    orig_gen = PL.generate_answer
    orig_sq = PL.RagPipeline._search_queries

    def sq(self, queries, models):
        r = orig_sq(self, queries, models)
        final = r.get(self.stage) or []
        rec.last_ids = [h.chunk_id for h in sorted(final, key=lambda h: h.rank)]
        return r

    def gen(question, chunks, models, deadline, client, prompt_version, **kw):
        if not enabled:
            return orig_gen(question, chunks, models, deadline, client, prompt_version, **kw)
        have = {c.chunk_id for c in chunks}
        ev = assembler.rel.ev
        cands = [ev[i] for i in rec.last_ids if i in ev and i not in have]
        res = assembler.assemble(question, models, list(chunks), cands)
        rec.assembled = res
        return orig_gen(
            question, [u.chunk for u in res.units], models, deadline, client, prompt_version, **kw
        )

    anchors = AnchorIndex(assembler.rel.ev)
    orig_ans = PL.RagPipeline.answer

    def ans(self, question, deadline, trace=None):
        rec.assembled = None
        r = orig_ans(self, question, deadline, trace)
        if enabled and rec.assembled is not None:
            r, rec.citation_map = finalize(r, rec.assembled.units, anchors)
            if trace is not None:
                trace["af_ultimate_citation_map"] = rec.citation_map
                trace["af_ultimate_context"] = [u.chunk.chunk_id for u in rec.assembled.units]
        return r

    PL.RagPipeline._search_queries = sq
    PL.generate_answer = gen
    PL.RagPipeline.answer = ans
    try:
        yield rec
    finally:
        PL.RagPipeline._search_queries = orig_sq
        PL.generate_answer = orig_gen
        PL.RagPipeline.answer = orig_ans
