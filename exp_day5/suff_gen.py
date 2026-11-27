"""Evidence-Sufficient Generation 층 (ESG) — `generate_answer` 를 감싸는 후처리. pipeline.py 를 수정하지 않는다.

진단 근거(docs/DAY5_SUFFICIENCY_ROOT_CAUSE.md): MAXIMUM30 운영 구성에서 숫자로 확인되는 필수 사실의 98% 가 최종 컨텍스트에 이미 있는데
답변이 정확한 것은 74% — 병목은 근거 조립이 아니라 '근거가 충분한데 생성이 빠뜨리거나 틀리는' 단계다. 실패 유형:
 (1) 인용한 사실의 측정 기준·각주(ISO 번호, 측정 조건)를 답변에서 빠뜨림
 (2) 컨텍스트에 값이 있는데 "확인되지 않습니다" 로 답하거나 일부만 있는데 전체 거부
 (3) 비교 질문에서 일부 모델의 값 누락

checklist (A0, LLM 호출 0): 생성 전에 질문의 (모델 × 항목) 중 최종 컨텍스트에 사실 셀이 있는 것을 '답해야 할 항목'으로 질문 뒤에 붙인다(값은 넣지 않고
  근거 번호만 가리킨다. '-' 로만 표기된 칸은 그 상태를 그대로 말하게 한다). 질문 세부 조건 분해 + 3상태(값 있음/'-' 표기/기재 없음) 구분 장치다.
attach (A1, LLM 호출 0): 인용한 사실 청크의 값이 답변에 쓰였고 그 청크의 각주 첫 문장이 답변에 없으면 '※ 항목: 각주' 한 줄을 덧붙인다(원문 그대로).
repair (A2, 조건부 LLM 호출 최대 1회): 관계 사실 저장소의 (질문 모델 × 질문 항목) 셀이 최종 컨텍스트에 있는데
  T1 답변이 그 값을 '확인되지 않음'으로 말하거나 / T2 전체 거부이거나 / T3 질문 모델 일부의 값이 답변에 없으면, 같은 컨텍스트로 한 번 다시 생성한다.
  질문 뒤에 '근거 [n] 에 해당 항목 값이 있다'는 사실 안내만 붙인다(새 규칙·정답 문장·qid 없음). 셀이 없으면 아무것도 하지 않는다.
세 모델·항목 일치는 relation_retrieval.RelationIndex(LEXICON) 를 재사용한다(문항별 규칙 없음).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .relation_retrieval import RelationIndex, compact

NOT_FOUND = re.compile(
    r"확인되지 않|확인할 수 없|찾을 수 없|기재되어 있지 않|나와 있지 않|제공되지 않|알 수 없"
)
NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")
LEGEND_REF = re.compile(r"각주 정의 (\d+)쪽")
NL = chr(10)
SUBQ_HEAD = "[세부 질문] 질문을 아래 세부 질문으로 나눴습니다. 각 세부 질문에 빠짐없이 답하고, 근거에 없는 세부 질문은 '자료에 기재되지 않음'으로 구분하세요."


def _nums(s: str) -> list[str]:
    return [t.replace(",", "") for t in NUM.findall(s)]


def _present(value_raw: str, answer: str) -> bool:
    toks = _nums(value_raw)
    ans = answer.replace(",", "")
    if toks:
        return all(t in ans for t in toks)
    return compact(value_raw)[:8] in compact(answer)


def first_sentence(foot: str) -> str:
    foot = re.sub(r"https?://\S+|www\.\S+", "", foot)
    s = re.split(r"(?<=[.。])\s", foot.strip())[0].strip()
    s = re.sub(r"\s*자세한 내용은.*$", "", s).strip()
    return s


@dataclass
class ESG:
    index: RelationIndex
    attach: bool = True  # 실측 효과 확인(E +0.022, 악화 0): 유일한 권고 기능, 호출·토큰 0
    repair: bool = False  # 보류: 발동 ≤7%, 단독 효과 분리 불가
    checklist: bool = False  # 보류: 토큰 +8.7%, 보류 세트에서 Answer 개선 재현 안 됨
    subq: bool = False
    last_queries: list = field(default_factory=list)
    stats: dict = field(
        default_factory=lambda: {
            "attach": 0,
            "T1": 0,
            "T2": 0,
            "T3": 0,
            "repair_calls": 0,
            "checklist": 0,
            "subq": 0,
        }
    )

    # ───────── 사실 셀 ─────────
    def matched_facts(
        self, question: str, models: list[str], chunk_ids: set[str], statuses=("stated",)
    ) -> list[dict]:
        attrs, modes = self.index.parse(question)
        out = []
        for m in dict.fromkeys(models):
            for f in self.index.by_model.get(m, []):
                if not f["table_id"] or f["value_status"] not in statuses:
                    continue
                if not any(self.index._score(f, a, modes) for a in attrs):
                    continue
                own = [
                    c
                    for c in f["source_chunk_ids"]
                    if c in chunk_ids and 200 < int(c.rsplit(":", 1)[1]) < 300
                ]
                if own:
                    out.append({**f, "_chunk": own[0]})
        return out

    # ───────── A0: 답해야 할 항목 체크리스트 ─────────
    def checklist_hint(self, question: str, models: list[str], chunks) -> str | None:
        ids = [c.chunk_id for c in chunks]
        facts = self.matched_facts(question, models, set(ids), statuses=("stated", "dash_marked"))
        if not facts:
            return None
        nums = {c: i + 1 for i, c in enumerate(ids)}
        seen, lines = set(), []
        for f in facts:
            label = f["attribute_raw"]
            key = (f["model"], label)
            if key in seen:
                continue
            seen.add(key)
            tag = (
                " — 표에 '-' 로만 표기됨(미지원으로 단정하지 말고 표기 그대로 말하기)"
                if f["value_status"] == "dash_marked"
                else ""
            )
            lines.append(f"- {f['model']} · {label} (근거 [{nums[f['_chunk']]}]){tag}")
            if len(lines) >= 10:
                break
        self.stats["checklist"] += 1
        head = (
            "[답해야 할 항목] 질문이 묻는 아래 항목을 하나도 빠뜨리지 말고 답하세요. 값이 있으면 그 값과 함께 적힌 측정 기준·각주 조건을 같이 말하고, "
            "근거에 항목이 아예 없으면 '자료에 기재되지 않음'으로 구분하세요."
        )
        return "\n\n" + head + "\n" + "\n".join(lines)

    # ───────── A1: 기준·각주 덧붙임 ─────────
    def legend_chunk(self, text: str, doc_id: str) -> str | None:
        """사실 청크가 '(각주 정의 N쪽)' 이면 그 쪽을 덮는 각주 범례 청크 ID."""
        m = LEGEND_REF.search(text)
        if not m:
            return None
        page = int(m.group(1))
        for cid, c in self.index.chunks.items():
            if (
                c.document_id == doc_id
                and c.chunk_type == "footnote"
                and c.page_start <= page <= c.page_end
            ):
                return cid
        return None

    def attach_basis(
        self, answer: str, citations: list[str], chunk_texts: dict[str, str]
    ) -> tuple[str, list[str]]:
        """(덧붙인 답변, 함께 인용할 범례 청크 ID 목록). 값이 답변에 쓰였고 각주가 있는 인용 청크에만 작동한다."""
        add: list[tuple[str, str]] = []
        legends: list[str] = []
        for cid in citations:
            text = chunk_texts.get(cid, "")
            lines = text.split(NL)
            foot = [ln for ln in lines if ln.startswith("각주 ")]
            vals = [ln for ln in lines if "|" in ln and not ln.startswith("§")]
            if not foot or not vals:
                continue
            value_part = " ".join(v.split("|")[-1] for v in vals)
            if not _present(value_part, answer):
                continue
            label = vals[0].split("|")[1].split(">")[-1].strip() if vals[0].count("|") >= 2 else ""
            for ln in foot:
                sent = first_sentence(ln.split(":", 1)[1] if ":" in ln else ln)
                if not sent or compact(sent)[:10] in compact(answer):
                    continue
                key = (label, sent)
                if key not in add:
                    add.append(key)
            doc = cid.split(":")[0]
            lg = self.legend_chunk(text, doc)
            if lg and lg not in citations and lg not in legends:
                legends.append(lg)
        if legends:
            self.stats["legend_cited"] = self.stats.get("legend_cited", 0) + len(legends)
        if not add:
            return answer, legends
        self.stats["attach"] += 1
        notes = NL.join(f"※ {lab}: {s}" if lab else f"※ {s}" for lab, s in add)
        return answer.rstrip() + NL + notes, legends

    # ───────── A2: 조건부 재생성 ─────────
    def repair_hint(
        self, question: str, models: list[str], chunks, status: str, answer: str
    ) -> str | None:
        ids = [c.chunk_id for c in chunks]
        facts = self.matched_facts(question, models, set(ids))
        if not facts:
            return None
        nums = {c: i + 1 for i, c in enumerate(ids)}
        refs = lambda fs: ", ".join(f"[{nums[f['_chunk']]}]" for f in fs)  # noqa: E731
        if status == "insufficient_evidence":
            self.stats["T2"] += 1
            return f"\n\n[사실 안내] 근거 {refs(facts)} 에 질문이 묻는 항목의 값이 기재되어 있습니다. 전체를 거부하지 말고, 근거에 값이 있는 항목은 그 값으로 답하고 근거에 없는 항목만 '자료에 기재되지 않음'으로 구분해 답하세요."
        if NOT_FOUND.search(answer):
            hit = [f for f in facts if not _present(f["value_raw"], answer)]
            if hit:
                self.stats["T1"] += 1
                return f"\n\n[사실 안내] 근거 {refs(hit)} 에 질문이 묻는 항목의 값이 기재되어 있습니다. '확인되지 않음'으로 답하지 말고 해당 근거의 값을 사용해 답하세요."
        qm = [m for m in dict.fromkeys(models)]
        if len(qm) >= 2:
            miss = [f for f in facts if not _present(f["value_raw"], answer)]
            if (
                miss
                and len({f["model"] for f in miss}) >= 1
                and len({f["model"] for f in facts}) >= 2
            ):
                self.stats["T3"] += 1
                return f"\n\n[사실 안내] 질문의 각 모델 값이 근거 {refs(miss)} 에 기재되어 있습니다. 질문이 비교하는 모든 모델의 값을 빠짐없이 답에 포함하세요."
        return None


def install(esg: ESG, chunk_text: dict[str, str]) -> None:
    """brag.pipeline.generate_answer 를 ESG 가 감싼 함수로 교체한다."""
    import brag.pipeline as bp
    from brag.generate.generator import generate_answer as orig
    from brag.schemas import Status

    if esg.subq:
        import brag.generate.llm_steps as ls

        orig_dec = ls.decompose

        def dec(question, client, deadline, **kw):
            out = orig_dec(question, client, deadline, **kw)
            esg.last_queries = list(
                out[0]
            )  # [원질문, 하위 검색어...] — 검색용 분해를 생성에도 재사용(추가 호출 없음)
            return out

        ls.decompose = dec

    def wrapped(question, chunks, models, deadline, client, prompt_version, **kw):
        q1 = question
        if (
            esg.subq
            and esg.last_queries
            and esg.last_queries[0] == question
            and len(esg.last_queries) > 1
        ):
            subs = esg.last_queries[1:]
            esg.stats["subq"] += 1
            q1 = (
                question
                + chr(10) * 2
                + SUBQ_HEAD
                + chr(10)
                + chr(10).join(f"{i}. {t}" for i, t in enumerate(subs, 1))
            )
        esg.last_queries = []
        if esg.checklist:
            cl = esg.checklist_hint(question, models, chunks)
            if cl:
                q1 = q1 + cl
        gen = orig(q1, chunks, models, deadline, client, prompt_version, **kw)
        if (
            esg.repair
            and gen.status in (Status.ANSWERED, Status.INSUFFICIENT_EVIDENCE)
            and not deadline.expired()
        ):
            hint = esg.repair_hint(question, models, chunks, gen.status.value, gen.answer)
            if hint:
                esg.stats["repair_calls"] += 1
                gen2 = orig(q1 + hint, chunks, models, deadline, client, prompt_version, **kw)
                gen2.llm_calls = gen.llm_calls + gen2.llm_calls
                if gen2.status == Status.ANSWERED:
                    gen = gen2
                else:
                    gen.llm_calls = gen2.llm_calls
        if esg.attach and gen.status == Status.ANSWERED:
            gen.answer, legends = esg.attach_basis(gen.answer, gen.citations, chunk_text)
            gen.citations = gen.citations + legends
        return gen

    bp.generate_answer = wrapped


def load(facts: Path, chunk_files: list[Path]) -> tuple[RelationIndex, dict[str, str]]:
    import json

    from brag.schemas import Chunk

    chunks = {}
    texts = {}
    for p in chunk_files:
        for ln in Path(p).read_text(encoding="utf-8").splitlines():
            if ln.strip():
                d = json.loads(ln)
                texts[d["chunk_id"]] = d["text"]
                chunks[d["chunk_id"]] = Chunk(
                    **{k: v for k, v in d.items() if k in Chunk.model_fields}
                )
    return RelationIndex(facts, chunks), texts
