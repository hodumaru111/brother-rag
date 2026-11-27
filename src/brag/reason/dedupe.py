"""같은 쪽 조각 청크의 겹친 줄 제거 (LLM 호출 0, 정보 손실 없음, 기본 꺼짐: optimization.dedupe_overlap.enabled).

조각 청크(sub400o3p)는 이웃 조각과 3줄이 겹치고, 같은 쪽의 사양 행 청크는 같은 각주·출처 줄을 반복한다. 생성 입력에서 같은 (문서, 쪽)의 앞 근거에
이미 나온 줄(4자 이상)을 뒤쪽 근거에서 지운다. 모든 줄이 겹치면 그 근거는 컨텍스트에서 뺀다(같은 쪽 앞 근거가 그 줄을 모두 갖는다).
chunk_id·쪽은 그대로라 인용·evidence 변환은 바뀌지 않는다. AF-ULT 의 C2 `dedupe_overlap`(af_ultimate/c1c2.py)과 같은 규칙을 운영 경로
(요청 단위 지역 변수, 런타임 패치 없음)로 옮긴 것이다. 근거 번호는 남은 근거 순서로 다시 매겨진다.
"""

from __future__ import annotations

from collections import defaultdict

from brag.schemas import Chunk

MIN_LINE = 4


def dedupe_overlap(chunks: list[Chunk], keep_ids: set[str] | None = None) -> list[Chunk]:
    """chunks 순서대로, 같은 (document_id, page_start) 의 앞 청크에 이미 나온 줄을 뒤 청크에서 제거한다.

    keep_ids: 줄이 모두 겹쳐도 컨텍스트에서 빼지 않을 청크(예: 결정론 판단이 근거로 가리킨 사실 청크).
    """
    seen: dict[tuple[str, int], set[str]] = defaultdict(set)
    out: list[Chunk] = []
    for c in chunks:
        if c.chunk_type == "table_row":
            # 사양 행·기능 적용 행은 모델·항목·각주 줄이 한 덩어리로 뜻을 가진다(같은 쪽 다른 모델 행도 같은 각주 줄을 갖는다).
            # 줄을 지우면 각주가 앞 모델 행에만 붙은 것처럼 보이므로 건드리지 않는다(실측: 브로슈어 복합 질문 Answer 하락).
            out.append(c)
            continue
        key = (c.document_id, c.page_start)
        lines = c.text.split("\n")
        keep = [ln for ln in lines if not (len(ln.strip()) >= MIN_LINE and ln.strip() in seen[key])]
        for ln in lines:
            if ln.strip():
                seen[key].add(ln.strip())
        if not any(ln.strip() for ln in keep):
            if keep_ids and c.chunk_id in keep_ids:
                out.append(c)
            continue
        out.append(c if len(keep) == len(lines) else c.model_copy(update={"text": "\n".join(keep)}))
    return out
