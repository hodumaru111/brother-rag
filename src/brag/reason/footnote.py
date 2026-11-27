"""값 청크와 각주 범례 청크의 동반 근거 검증 + 답변 각주 덧붙임 (LLM 호출 없음).

브로슈어 사양 칸 청크(D1)는 값이 있는 쪽(예 7쪽)과 각주 정의가 있는 쪽(예 6쪽)이 다르다. 값 청크는 본문에
'각주 (v): 문장' 줄과 '(각주 정의 6쪽)' 표기를 갖고, 6쪽 범례 청크에 같은 번호·같은 문장 줄이 '[6쪽]' 표기와 함께 있다.
이 모듈은 그 실제 원문 관계가 성립할 때만 범례 청크를 동반 근거로 인정한다. 검증 조건(모두 만족해야 한다):

1. 값 청크가 이미 검증된 인용이다(호출자 책임: valid_citation_chunks 통과). 동반 근거는 인용된 청크에서만 파생된다.
2. 같은 문서이고, 범례 청크 chunk_type 이 footnote 이며, 값 청크가 가리킨 '각주 정의 N쪽' 의 N 이 범례 청크 쪽 범위 안이다.
3. 값 청크 적용 모델이 범례 청크 적용 모델의 부분집합이다(다른 모델 값의 범례가 아니다).
4. 값 청크의 각주 번호 중 하나 이상이 범례 청크에 같은 번호·같은 문장 줄(공백 무시 앞 20자 일치)로 있고, 그 줄의 '[N쪽]' 표기가
   값 청크가 가리킨 쪽과 같다. 번호·문장이 하나도 맞지 않으면 인정하지 않는다.

전체 인용 허용 목록을 넓히지 않는다: 검색되지 않은 임의 쪽·청크는 값 청크와 위 관계가 없으면 근거가 되지 못한다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

from brag.schemas import Chunk, ChunkType

NL = "\n"
FOOT_LINE = re.compile(r"^각주\s*\(?([^)\s:]+)\)?\s*:\s*(.+?)(?:\s*\[(\d+)쪽\])?\s*$")
LEGEND_REF = re.compile(r"각주 정의 (\d+)쪽")
_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s)


def footnotes_of(text: str) -> dict[str, str]:
    """청크 본문의 '각주 (번호): 문장' 줄 → {번호: 문장}. 범례 청크의 줄도 같은 형식이다."""
    out: dict[str, str] = {}
    for ln in text.split(NL):
        m = FOOT_LINE.match(ln.strip())
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out


def legend_pages(text: str) -> list[int]:
    return [int(x) for x in LEGEND_REF.findall(text)]


def _first_sentence(foot: str) -> str:
    foot = re.sub(r"https?://\S+|www\.\S+", "", foot)
    s = re.split(r"(?<=[.。])\s", foot.strip())[0].strip()
    return re.sub(r"\s*자세한 내용은.*$", "", s).strip()


def verify_legend(value: Chunk, legend: Chunk) -> list[str]:
    """값 청크 ↔ 범례 청크 관계가 성립하면 검증된 각주 번호 목록, 아니면 []."""
    if legend.chunk_id == value.chunk_id or legend.chunk_type != ChunkType.FOOTNOTE:
        return []
    if legend.document_id != value.document_id:
        return []
    pages = legend_pages(value.text)
    if not pages or not any(legend.page_start <= p <= legend.page_end for p in pages):
        return []
    if not set(value.applicable_models) <= set(legend.applicable_models):
        return []
    vfoot, lfoot = footnotes_of(value.text), footnotes_of(legend.text)
    marks = {}
    for ln in legend.text.split(NL):
        m = FOOT_LINE.match(ln.strip())
        if m:
            marks[m.group(1)] = int(m.group(3)) if m.group(3) else None
    ok: list[str] = []
    for fid, sent in vfoot.items():
        lsent = lfoot.get(fid)
        if lsent is None or compact(sent)[:20] != compact(lsent)[:20]:
            continue
        mark = marks.get(fid)
        if mark is not None and mark not in pages:
            continue
        ok.append(fid)
    return ok


def companion_chunks(
    cited: Sequence[Chunk], footnote_chunks: Iterable[Chunk], question_models: Iterable[str] = ()
) -> list[Chunk]:
    """검증된 인용 청크마다 관계가 성립하는 범례 청크를 모은다(중복 제거, 인용에 이미 있으면 제외).

    question_models 가 있으면 범례 청크도 그 모델 중 하나 이상에 적용돼야 한다(교차 모델 인용 차단과 같은 조건).
    """
    legends = list(footnote_chunks)
    qm = set(question_models)
    have = {c.chunk_id for c in cited}
    out: list[Chunk] = []
    for v in cited:
        if not legend_pages(v.text):
            continue
        for lg in legends:
            if lg.chunk_id in have or any(o.chunk_id == lg.chunk_id for o in out):
                continue
            if qm and not qm & set(lg.applicable_models):
                continue
            if verify_legend(v, lg):
                out.append(lg)
    return out


def footnote_notes(answer: str, cited: Sequence[Chunk]) -> str:
    """답변에 쓰인 값의 각주(측정 기준) 첫 문장이 답변에 없으면 '※ 항목: 각주' 줄을 덧붙인 답변을 돌려준다.

    값이 답변에 쓰였을 때만, 인용 청크 본문의 각주 줄 그대로(원문)만 덧붙인다. 해당 없으면 answer 를 그대로 돌려준다.
    """
    add: list[tuple[str, str]] = []
    ans = answer.replace(",", "")
    for c in cited:
        lines = c.text.split(NL)
        foot = [ln for ln in lines if ln.startswith("각주 ")]
        vals = [ln for ln in lines if "|" in ln and not ln.startswith("§")]
        if not foot or not vals:
            continue
        value_part = " ".join(v.split("|")[-1] for v in vals).replace(",", "")
        toks = [t.replace(",", "") for t in _NUM.findall(value_part)]
        used = all(t in ans for t in toks) if toks else compact(value_part)[:8] in compact(answer)
        if not used:
            continue
        label = vals[0].split("|")[1].split(">")[-1].strip() if vals[0].count("|") >= 2 else ""
        for ln in foot:
            sent = _first_sentence(ln.split(":", 1)[1] if ":" in ln else ln)
            if not sent or compact(sent)[:10] in compact(answer):
                continue
            if (label, sent) not in add:
                add.append((label, sent))
    if not add:
        return answer
    notes = NL.join(f"※ {lab}: {s}" if lab else f"※ {s}" for lab, s in add)
    return answer.rstrip() + NL + notes
