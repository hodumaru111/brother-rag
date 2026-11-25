"""쪽 단위 청크를 쪽보다 작은 조각 청크로 나눈다 (#115·#118 저토큰 구성 C 의 청크).

python scripts/build_subchunks.py --chunks data/processed/chunks.jsonl --out data/processed/chunks_sub.jsonl
    [--target 400] [--overlap 3]

- 쪽 본문을 줄 경계에서 target 글자 안팎으로 나누고, 앞 조각의 마지막 overlap 줄을 다음 조각 앞에 겹친다
  (사양표는 칸 하나가 한 줄이라 모델 목록 줄과 값 줄이 조각 경계에서 끊기지 않게).
- 조각 첫 줄 머리글: "§ 절 경로 전체 > 가장 가까운 '○○ 사양' 표 제목" (계층 질문·표 맥락용).
- chunk_id 는 같은 쪽 0001.. 순번. 문서·쪽·적용 모델 등 메타데이터는 쪽 청크에서 그대로 물려받는다.
- 짧은 쪽(target x 1.3 이하) 또는 3줄 미만인 쪽은 그대로 둔다. LLM 호출 없음, 결과는 입력에 대해 결정적이다.
- 출력은 파생 데이터다 (커밋 금지). 색인은 build_index --reuse-index 로 바뀐 청크만 임베딩한다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

TABLE_HEAD = re.compile(r"^[가-힣A-Za-z/ ()]{2,20}사양$")  # 사양표 제목 줄 (예: 복사 사양)


def header(chunk: dict, table: str) -> str:
    path = chunk.get("section_path") or chunk.get("section") or chunk.get("title") or ""
    path = path.removeprefix("Home > ").strip()[:90]
    parts = [path] + ([table] if table and table != path.split(" > ")[-1] else [])
    return "§ " + " > ".join(p for p in parts if p) if any(parts) else ""


def split(lines: list[str], target: int, overlap: int) -> list[tuple[int, list[str]]]:
    """[(시작 줄 번호, 줄 목록)]. 마지막 조각이 target/3 보다 짧으면 앞 조각에 붙인다.

    다음 조각 앞에 실제로 겹쳐 넣은 줄 수(carried)를 따로 세어, 마지막 조각을 앞 조각에 붙일 때
    겹친 줄만 빼고 새 줄은 잃지 않는다 (앞 조각이 overlap 줄보다 짧은 경우 포함, #121 A 리뷰 1).
    """
    segs: list[tuple[int, list[str]]] = []
    cur: list[str] = []
    carried = n = start = 0
    for idx, ln in enumerate(lines):
        if not cur:
            start = idx
        cur.append(ln)
        n += len(ln) + 1
        if n >= target:
            segs.append((start, cur))
            cur = cur[-overlap:] if overlap else []
            carried = len(cur)
            start = idx - len(cur) + 1
            n = sum(len(x) + 1 for x in cur)
    rest = cur[carried:] if segs else cur
    if rest:
        if segs and sum(len(x) + 1 for x in rest) < target // 3:
            segs[-1] = (segs[-1][0], segs[-1][1] + rest)
        else:
            segs.append((start, cur))
    return segs


def subchunk(chunk: dict, target: int, overlap: int) -> list[dict]:
    lines = [ln for ln in chunk["text"].split("\n") if ln.strip()]
    if len(chunk["text"]) <= target * 1.3 or len(lines) < 3:
        return [chunk]
    doc, page, _ = chunk["chunk_id"].split(":")
    out = []
    for i, (start, seg) in enumerate(split(lines, target, overlap), 1):
        table = next(
            (x.strip() for x in reversed(lines[: start + 1]) if TABLE_HEAD.match(x.strip())), ""
        )
        h = header(chunk, table)
        body = "\n".join(seg)
        d = dict(chunk)
        d["chunk_id"] = f"{doc}:{page}:{i:04d}"
        d["text"] = f"{h}\n{body}" if h and not body.startswith(h) else body
        out.append(d)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--chunks", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--target", type=int, default=400)
    ap.add_argument("--overlap", type=int, default=3)
    a = ap.parse_args(argv)
    out = []
    for raw in a.chunks.open(encoding="utf-8"):
        out += subchunk(json.loads(raw), a.target, a.overlap)
    with a.out.open("w", encoding="utf-8", newline="\n") as f:
        for d in out:
            f.write(json.dumps(d, ensure_ascii=False) + "\n")
    print(f"{len(out)} chunks -> {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
