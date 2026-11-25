"""사양표를 PDF 배치(표 칸 위치)로 복원해 '모델 | 표 > 항목 | 값' 사실 문장 청크를 만든다 (#118, LLM 없음).

python scripts/build_tablefacts.py --chunks data/processed/chunks.jsonl --out data/processed/chunks_tablefacts.jsonl
    [--max-chars 350] [--common-label "공통 표기"] [--clean-items]
- PyMuPDF find_tables 로 표의 행·칸 위치(bbox)를 얻고, 칸 글자는 그 영역을 일반 추출로 다시 읽는다
  (표 인식이 돌려주는 칸 글자는 구두점 순서가 깨지므로 쓰지 않는다).
- 항목 = 값 칸 앞 칸들(병합 칸은 위 행 값을 이어 씀). 값 칸 안의 '• (모델 목록)' 묶음과 그 뒤 값의 짝을 규칙으로 정한다.
- 모델 묶음이 있는 값 -> 모델별 사실 문장 "모델 | 표 > 항목 | 값". 모델 묶음 없는 값 -> '공통 표기' 문장(특정 모델이라고 단정하지 않음).
- 항목 칸에 모델 목록이 있으면 그 모델들로 제한한다. 대상 10개 모델만 남긴다.
- 출력: (쪽, 표, 모델|공통) 마다 max_chars 이하 청크, chunk_type=table_row, chunk_id 는 같은 쪽 0201.. 순번.
"""

import argparse
import json
import re
import sys
from pathlib import Path

import pymupdf

from brag.models import in_scope_codes

ap = argparse.ArgumentParser(description="사양표 -> 사실 문장 청크")
ap.add_argument("--chunks", required=True)
ap.add_argument("--out", required=True)
ap.add_argument("--root", default=".")
ap.add_argument("--max-chars", type=int, default=350)
ap.add_argument("--common-label", default="공통 표기")
ap.add_argument(
    "--clean-items",
    action="store_true",
    help="항목 이름의 '( >' 같은 추출 찌꺼기 정리 (#118 C 개선판)",
)
ap.add_argument(
    "--merge-common",
    action="store_true",
    help="같은 쪽·표의 공통 값을 모델별 사실 청크에도 함께 넣기 (#121 후속, Answer 개선 실험)",
)
ap.add_argument(
    "--audit-csv",
    help="원문 대조용 표 (chunk_id, 문서, 쪽, 표, 모델, 항목, 값) — 파생 데이터, 커밋 금지",
)
args = ap.parse_args()
root = Path(args.root)
pages_path, dst, MAX = args.chunks, args.out, args.max_chars
MODEL = re.compile(r"(?:DCP|MFC|HL)-[A-Z]\d{3,4}[A-Z]*")
HEAD = re.compile(r"^[가-힣A-Za-z/ ()]{1,20}사양$")
manifest = json.loads((root / "data" / "manifest.json").read_text(encoding="utf-8"))
files = {d["document_id"]: d["file_name"] for d in manifest["documents"]}

pages = {}
for raw in open(pages_path, encoding="utf-8"):
    c = json.loads(raw)
    pages[(c["document_id"], c["page_start"])] = c
spec = sorted(
    [c for c in pages.values() if "부록 > 사양" in (c.get("section_path") or "")],
    key=lambda c: (c["document_id"], c["page_start"]),
)


def clean(s):
    return " ".join(s.split())


def segments(cell):
    """값 칸 -> [(모델 목록 또는 None, 값 문자열)]."""
    lines = [ln.strip() for ln in cell.split("\n") if ln.strip() and ln.strip() != "•"]
    segs, models, vals, in_models = [], None, [], False
    for ln in lines:
        is_model_line = MODEL.search(ln) and not re.sub(r"[\s/()•\-]", "", MODEL.sub("", ln))
        if is_model_line or (MODEL.search(ln) and in_models):
            if not in_models and (vals or models is not None):
                segs.append((models, vals))
                vals = []
                models = []
            models = (models or []) + MODEL.findall(ln)
            in_models = not ln.rstrip().endswith(")") and ln.rstrip().endswith("/")
            continue
        in_models = False
        vals.append(ln)
    if vals or models is not None:
        segs.append((models, vals))
    return [(m, clean(" ".join(v))) for m, v in segs if v]


stats = {"rows": 0, "model_facts": 0, "common_facts": 0, "skipped_out_of_scope": 0}
groups: dict[tuple, list[str]] = {}
for c in spec:
    doc, no = c["document_id"], c["page_start"]
    page = pymupdf.open(root / "data" / "raw" / files[doc])[no - 1]
    page_norm = re.sub(r"\s+", "", page.get_text("text"))
    for t in page.find_tables().tables:
        above = page.get_text(
            "text", clip=pymupdf.Rect(0, max(0, t.bbox[1] - 60), page.rect.x1, t.bbox[1])
        ).split("\n")
        title = next((ln.strip() for ln in reversed(above) if HEAD.match(ln.strip())), "")
        if not title:  # 쪽 위쪽에서 가장 가까운 '○○ 사양' 제목
            alltxt = page.get_text("text", clip=pymupdf.Rect(0, 0, page.rect.x1, t.bbox[1])).split(
                "\n"
            )
            title = next((ln.strip() for ln in reversed(alltxt) if HEAD.match(ln.strip())), "사양")
        carry: list[str] = []
        for r in t.rows:
            txt = [
                page.get_text("text", clip=pymupdf.Rect(b)).strip() if b else "" for b in r.cells
            ]
            if len(txt) < 2:
                continue
            *items, value = txt
            if len(carry) < len(items):
                carry += [""] * (len(items) - len(carry))
            for i, x in enumerate(items):
                if x:
                    carry[i] = x
                    carry[i + 1 :] = [""] * (len(carry) - i - 1)
            item_cells = [clean(x) for x in carry[: len(items)] if x]
            item_models = [m for x in item_cells for m in MODEL.findall(x)]
            item = " > ".join(
                clean(MODEL.sub("", x).replace("()", "").replace("(/", "(").strip(" /"))
                for x in item_cells
            )
            item = re.sub(r"\s*\([\s/]*\)", "", item)
            item = re.sub(r"\s*\(?\s*(/\s*)+\)?", " ", item)
            if args.clean_items:
                item = re.sub(r"\s*\(\s*(?=>|$)", " ", item)
                item = re.sub(r"\s*>\s*\)\s*", " > ", item)
                item = re.sub(r"\s+", " ", item).replace("입 력", "입력")
            item = item.strip(" >")
            if not value or not item:
                continue
            stats["rows"] += 1
            for models, val in segments(value):
                if re.sub(r"\s+", "", val) not in page_norm:
                    continue
                # 값 칸 모델 묶음과 항목 칸 모델 범위가 함께 있으면 교집합 (#121 A 리뷰 2)
                if models and item_models:
                    scope = [m for m in models if m in item_models]
                    if not scope:
                        stats["skipped_no_overlap"] = stats.get("skipped_no_overlap", 0) + 1
                        continue
                else:
                    scope = models if models else (item_models or None)
                fact = f"{title} > {item} | {val}"
                if scope:
                    targets = [
                        m for m in in_scope_codes(" ".join(scope)) if m in c["applicable_models"]
                    ]
                    if not targets:
                        stats["skipped_out_of_scope"] += 1
                        continue
                    for m in targets:
                        groups.setdefault((doc, no, title, m), []).append(f"{m} | {fact}")
                        stats["model_facts"] += 1
                else:
                    groups.setdefault((doc, no, title, "공통"), []).append(
                        f"{args.common_label} | {fact}"
                    )
                    stats["common_facts"] += 1

if args.merge_common:
    # 같은 쪽·표의 공통 값을 그 표의 모델별 청크에도 함께 넣는다 (ADF 최대 매수처럼 모델 구분 없이 적힌
    # 수치가 모델별 청크와 함께 근거에 들어오게). 모델별 청크가 없는 표는 공통 청크를 그대로 둔다
    for key in [k for k in groups if k[3] == "공통"]:
        doc, no, title, _ = key
        owners = [k for k in groups if k[:3] == (doc, no, title) and k[3] != "공통"]
        if not owners:
            continue
        common = groups.pop(key)
        for k in owners:
            groups[k] = groups[k] + [
                ln.replace(f"{args.common_label} | ", f"{k[3]} | (공통 값) ") for ln in common
            ]
        stats["merged_common_tables"] = stats.get("merged_common_tables", 0) + 1

out, seq = [], {}
for (doc, no, title, who), facts in sorted(groups.items()):
    c = pages[(doc, no)]
    head = f"§ 사양 > {title} ({who})"
    parts, cur, size = [], [], len(head)
    for f in facts:
        if cur and size + len(f) + 1 > MAX:
            parts.append(cur)
            cur, size = [], len(head)
        cur.append(f)
        size += len(f) + 1
    if cur:
        parts.append(cur)
    for p in parts:
        seq[(doc, no)] = seq.get((doc, no), 200) + 1
        d = dict(c)
        d["chunk_id"] = f"{doc}:p{no:04d}:{seq[(doc, no)]:04d}"
        d["applicable_models"] = [who] if who != "공통" else list(c["applicable_models"])
        d["chunk_type"] = "table_row"
        d["text"] = head + "\n" + "\n".join(p)
        out.append(d)

with open(dst, "w", encoding="utf-8", newline="\n") as f:
    for d in out:
        f.write(json.dumps(d, ensure_ascii=False) + "\n")
print(stats, "chunks", len(out))

# ── 자동 검증 (#121 A 리뷰 2): 실패하면 종료 코드 1 ──
from brag.schemas import Chunk  # noqa: E402

errors: list[str] = []
ids = [d["chunk_id"] for d in out]
if len(ids) != len(set(ids)):
    errors.append("사실 청크 chunk_id 중복")
for d in out:
    try:
        Chunk(**d)
    except Exception as e:  # noqa: BLE001
        errors.append(f"{d['chunk_id']} 스키마 오류: {e}")
    if int(d["chunk_id"].split(":")[2]) <= 200:
        errors.append(f"{d['chunk_id']} 순번이 0201 미만 (조각 청크 순번과 겹칠 수 있음)")
    page = pages[(d["document_id"], d["page_start"])]
    page_norm = re.sub(r"\s+", "", page["text"])
    if not set(d["applicable_models"]) <= set(page["applicable_models"]):
        errors.append(f"{d['chunk_id']} 쪽 적용 모델 밖의 모델")
    for line in d["text"].split("\n")[1:]:
        value = line.rsplit(" | ", 1)[-1]
        if re.sub(r"\s+", "", value) not in page_norm:
            errors.append(f"{d['chunk_id']} 값이 쪽 원문에 없음: {value[:40]}")
if args.audit_csv:
    import csv

    with open(args.audit_csv, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(
            [
                "chunk_id",
                "document_id",
                "pdf_page",
                "table",
                "model",
                "item",
                "value",
                "원문 대조(일치?)",
            ]
        )
        for d in out:
            table = d["text"].split("\n")[0].removeprefix("§ 사양 > ").rsplit(" (", 1)[0]
            for line in d["text"].split("\n")[1:]:
                who, item_value = line.split(" | ", 1)
                item, value = item_value.rsplit(" | ", 1)
                w.writerow(
                    [d["chunk_id"], d["document_id"], d["page_start"], table, who, item, value, ""]
                )
print("검증:", "통과" if not errors else f"오류 {len(errors)}건")
for e in errors[:20]:
    print(" ", e)
sys.exit(1 if errors else 0)
