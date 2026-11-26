"""절의 '관련 모델:' 표기를 '기능 | 적용 | 미적용' 사실 청크로 만든다 (LLM 없음).

python scripts/build_applicability_facts.py --chunks data/processed/chunks_sub400o3p_tf.jsonl \
    --out data/processed/chunks_sub400o3p_tf_af.jsonl
- 설명서 쪽 청크의 '관련 모델: A/B/...' 줄과 그 위 제목 줄, section_path 로 기능 이름을 정한다.
- 적용 = 목록 안의 대상 10개 모델, 미적용 = 같은 문서 대상 모델 중 목록에 없는 모델.
- 출력 = 입력 청크 전체 + 사실 청크(chunk_type=table_row, 같은 쪽 순번 0401..). 질문 문구를 보지 않는다.
- 파생 데이터 — 커밋 금지.
"""

import argparse
import json
import re
import sys

from brag.models import in_scope_codes
from brag.schemas import Chunk

ap = argparse.ArgumentParser()
ap.add_argument("--chunks", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--seq-start", type=int, default=400)
a = ap.parse_args()

rows = [json.loads(line) for line in open(a.chunks, encoding="utf-8")]
REL = re.compile(r"관련 모델\s*:\s*([A-Z0-9/\-\s]+)")
doc_models: dict[str, set[str]] = {}
for c in rows:
    doc_models.setdefault(c["document_id"], set()).update(c["applicable_models"])

facts: dict[tuple, dict] = {}
for c in rows:
    if c.get("chunk_type") == "table_row" or "관련 모델" not in c["text"]:
        continue
    lines = c["text"].split("\n")
    for i, ln in enumerate(lines):
        m = REL.search(ln)
        if not m:
            continue
        listed = in_scope_codes(m.group(1).replace("/", " "))
        if not listed:
            continue
        head = next(
            (
                x.strip()
                for x in reversed(lines[:i])
                if x.strip() and not x.startswith(("§", "Home"))
            ),
            c.get("section") or "",
        )
        path = (c.get("section_path") or "").removeprefix("Home > ")
        key = (c["document_id"], c["page_start"], head)
        f = facts.setdefault(key, {"base": c, "path": path, "head": head, "listed": set()})
        f["listed"].update(listed)

out, seq = [], {}
for (doc, page, head), f in sorted(facts.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2])):
    allm = sorted(doc_models[doc])
    yes = [m for m in allm if m in f["listed"]]
    no = [m for m in allm if m not in f["listed"]]
    title = f["path"] if f["path"].endswith(head) else f"{f['path']} > {head}".strip(" >")
    seq[(doc, page)] = seq.get((doc, page), a.seq_start) + 1
    d = dict(f["base"])
    d["chunk_id"] = f"{doc}:p{page:04d}:{seq[(doc, page)]:04d}"
    d["chunk_type"] = "table_row"
    d["model_tag_source"] = "section"
    d["applicable_models"] = allm
    d["text"] = (
        f"§ 기능 적용 모델 > {title}\n"
        f"적용 모델 | {title} | {', '.join(yes)}\n"
        f"미적용 모델 | {title} | {', '.join(no) if no else '없음'}"
    )
    Chunk(**d)
    out.append(d)

ids = {c["chunk_id"] for c in rows}
clash = [d["chunk_id"] for d in out if d["chunk_id"] in ids]
if clash:
    sys.exit(f"chunk_id 충돌: {clash[:5]}")
with open(a.out, "w", encoding="utf-8", newline="\n") as fo:
    for d in rows + out:
        fo.write(json.dumps(d, ensure_ascii=False) + "\n")
print("facts", len(out), "total", len(rows) + len(out))
