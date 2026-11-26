"""AF 원자(AF-02v2: 모델 유효범위·조건·각주 본문이 검증된 표 행)에서 '표 사실 보충 칸' 청크를 만든다 — #121 build_tablefacts 의 결함 보완판 (API·임베딩 0).
보완: ① 공통 값을 쪽의 모든 모델에 붙이지 않고 원자의 models_effective 로만 적용 ② 각주 본문을 사실 줄 뒤에 함께 넣음(원문에 있는지 검증, 쪽이 다르면 쪽 표기)
 ③ model_tag_source=table_row ④ 검증을 모두 통과한 경우에만 파일 저장(safeio.publish_jsonl).
사용: python -m af_ultimate.tablefacts_af <출력 폴더> [--sub <조각 청크 jsonl>]   (ID 는 같은 쪽 0201.. — 조각 청크 순번과 겹치면 실패)"""

import csv
import hashlib
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate.safeio import publish_jsonl
from brag.models import TARGET_MODELS
from brag.schemas import Chunk, ChunkType

sq = lambda s: re.sub(r"\s+", "", s)  # noqa: E731
MAX_LINES_CHARS = 700


def load():
    def L(p):
        return [
            json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()
        ]  # noqa: E731

    d0 = {c["chunk_id"]: c for c in L(WORK / "D0-baseline/chunks.jsonl")}
    pages = {(c["document_id"], c["page_start"]): c for c in d0.values()}
    atoms = [a for a in L(WORK / "af/p2/data/AF-02v2/payload.jsonl") if a["level"] == "atomic"]
    return pages, atoms


def repair_inherited_header(atom):
    """Remove a stale merged child header when metadata identifies another sibling.

    Values, model scope, valid current-child headers and all footnotes are preserved.
    Search input changes too: repaired payloads require an embedding delta.
    """
    import copy

    fm = atom.get("fact_metadata", {})
    item = fm.get("item", "")
    children = [x["text"] if isinstance(x, dict) else x for x in fm.get("sub_labels", [])]
    lines = atom.get("evidence_text", "").split("\n")
    if (
        atom.get("level") != "atomic"
        or len(lines) < 3
        or not item
        or not children
        or sq(lines[0]) != sq(fm.get("table", ""))
    ):
        return atom
    merged = sq(lines[1])
    if not merged.startswith(sq(item)) or merged == sq(item):
        return atom
    suffix = merged[len(sq(item)) :]
    # Footnote markers around a valid child are not sibling-header contamination.
    bare_suffix = re.sub(r"^\d+|\d+$", "", re.sub(r"[^\w]+", "", suffix))
    if any(
        suffix == sq(child) or bare_suffix == re.sub(r"[^\w]+", "", sq(child)) for child in children
    ):
        return atom
    # Repair only when every declared child is already witnessed in the following lines.
    if not all(any(sq(child) in sq(line) for line in lines[2:]) for child in children):
        return atom
    old = atom["evidence_text"]
    if atom.get("text_sha256") and atom["text_sha256"] != hashlib.sha256(old.encode()).hexdigest():
        return atom
    # Preserve markers attached to the parent item (e.g. speed notes 1 and 2).
    parent = re.match(
        r"^\s*" + r"\s*".join(re.escape(c) for c in sq(item)) + r"(?P<refs>(?:\s+\d+\b)*)", lines[1]
    )
    lines[1] = item + (parent.group("refs") if parent else "")
    new = "\n".join(lines)
    if old not in atom.get("search_text", ""):
        return atom  # Cannot keep evidence and search provenance synchronized.
    fixed = copy.deepcopy(atom)
    fixed["evidence_text"] = new
    fixed["search_text"] = atom["search_text"].replace(old, new, 1)
    if "text_sha256" in fixed:
        fixed["text_sha256"] = hashlib.sha256(new.encode()).hexdigest()
    return fixed


def build(pages, atoms):
    doc_text = defaultdict(dict)
    for (doc, pg), c in pages.items():
        doc_text[doc][pg] = sq(c["text"])
    groups = defaultdict(list)
    for a in atoms:
        fm, sr = a["fact_metadata"], a["source_refs"]
        scope = set(TARGET_MODELS)
        models = tuple(m for m in (fm.get("models_effective") or []) if m in scope)
        if models:
            groups[(sr["document_id"], sr["page"], models, fm["table"])].append(a)
    rows, audit, dropped_fn = [], [], []
    seq = defaultdict(lambda: 200)
    for (doc, pg, models, table), items in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][3], kv[0][2])
    ):
        base = pages[(doc, pg)]
        lines, fns = [], {}
        for a in items:
            fm = a["fact_metadata"]
            label = " > ".join(
                [
                    fm["item"],
                    *[x["text"] if isinstance(x, dict) else x for x in fm.get("sub_labels", [])],
                ]
            )
            conds = fm.get("conditions") or []
            pre = " ".join(c["text"] for c in conds if c.get("attach") == "pre")
            post = " ".join(c["text"] for c in conds if c.get("attach") != "pre")
            val = " ".join(x for x in (pre, fm["value"], post) if x)
            refs = [f["ref"] for f in fm.get("footnotes") or []]
            lines.append(
                (f"{label} | {val}" + (f" [각주 {','.join(refs)}]" if refs else ""), refs, a)
            )
            for f in fm.get("footnotes") or []:
                where = next(
                    (
                        p
                        for p in (pg, *range(max(1, pg - 3), pg + 4))
                        if sq(f["body"])[:80] in doc_text[doc].get(p, "")
                    ),
                    None,
                )
                if where is None:
                    dropped_fn.append(
                        (a["chunk_id"], f["ref"])
                    )  # 원문에서 찾지 못한 각주 본문은 넣지 않는다(검증 실패로 기록)
                    continue
                fns[f["ref"]] = (f["body"], where)
        # 크기 분할(줄 단위) — 각주는 그 부분 줄이 참조하는 것만
        parts, cur, size = [], [], 0
        for ln in lines:
            if cur and size + len(ln[0]) > MAX_LINES_CHARS:
                parts.append(cur)
                cur, size = [], 0
            cur.append(ln)
            size += len(ln[0])
        parts.append(cur)
        for part in parts:
            seq[(doc, pg)] += 1
            cid = f"{doc}:p{pg:04d}:{seq[(doc, pg)]:04d}"
            head = f"§ 사양 > {table} ({'/'.join(models)})"
            body = [ln[0] for ln in part]
            used = sorted({r for ln in part for r in ln[1]})
            for r in used:
                if r in fns:
                    b, where = fns[r]
                    body.append(f"※ 각주 {r}{'' if where == pg else f' (p{where})'}: {b}")
            text = "\n".join([head, *body])
            ch = Chunk.model_validate(base).model_copy(
                update={
                    "chunk_id": cid,
                    "text": text,
                    "applicable_models": list(models),
                    "model_tag_source": "table_row",
                    "chunk_type": ChunkType.TABLE_ROW,
                }
            )
            rows.append(json.loads(ch.model_dump_json()))
            for ln in part:
                audit.append(
                    {
                        "chunk_id": cid,
                        "document_id": doc,
                        "pdf_page": pg,
                        "table": table,
                        "models": "/".join(models),
                        "line": ln[0],
                        "atom": ln[2]["chunk_id"],
                    }
                )
    return rows, audit, dropped_fn


def validators(pages, atoms, sub_ids, dropped_fn):
    page_sq = {k: sq(v["text"]) for k, v in pages.items()}

    def v_basic(rows):
        err, seen = [], set()
        for r in rows:
            Chunk.model_validate(r)
            cid = r["chunk_id"]
            if cid in seen or cid in sub_ids:
                err.append(f"ID 중복/조각 청크와 충돌: {cid}")
            seen.add(cid)
            if int(cid.split(":")[2]) <= 200:
                err.append(f"순번 0201 미만: {cid}")
            pm = set(pages[(r["document_id"], r["page_start"])]["applicable_models"])
            if not set(r["applicable_models"]) <= pm:
                err.append(f"쪽 적용 모델 밖: {cid}")
            if r["model_tag_source"] != "table_row" or r["chunk_type"] != "table_row":
                err.append(f"태그 불일치: {cid}")
        return err

    def v_verbatim(rows):
        err = []
        for r in rows:
            key = (r["document_id"], r["page_start"])
            for ln in r["text"].split("\n")[1:]:
                if ln.startswith("※ 각주"):
                    continue
                label, _, val = ln.partition(" | ")
                val = re.sub(r"\s*\[각주 [^\]]*\]$", "", val)
                for token in (label.split(" > ")[0], *re.split(r"\s+", val)[:0]):
                    if sq(token) not in page_sq[key]:
                        err.append(f"항목이 쪽 원문에 없음: {r['chunk_id']} {token[:30]}")
                # 값 전체(조건 포함)가 한 덩어리로 있지 않을 수 있어(칸 분리) 값 핵심 원자 단위로 검증
                core = [
                    w
                    for w in re.findall(r"[0-9][0-9.,]*\s?[A-Za-z%°℃㎜가-힣]*", val)
                    if len(w) >= 2
                ]
                miss = [w for w in core if sq(w) not in page_sq[key]]
                if miss:
                    err.append(f"값이 쪽 원문에 없음: {r['chunk_id']} {miss[:2]}")
        return err

    def v_footnotes(_rows):
        return [f"각주 본문을 원문에서 찾지 못함: {a}#{ref}" for a, ref in dropped_fn]

    def v_scope(rows):
        """모델 오귀속 점검: 줄 안에 모델 코드가 명시돼 있는데 청크 적용 모델 집합과 다르면 실패(#121 '70노즐' 유형: 일부 모델 값이 쪽의 모든 모델에 부여)."""
        err = []
        mre = re.compile(r"(?:DCP|MFC|HL)-[A-Z]\d{3,4}[A-Z]*")
        for r in rows:
            cm = set(r["applicable_models"])
            for ln in r["text"].split("\n")[1:]:
                if ln.startswith("※"):
                    continue
                named = set(mre.findall(ln)) & set(TARGET_MODELS)
                if named and named != cm:
                    err.append(
                        f"줄이 지정한 모델 {sorted(named)[:3]} 이 청크 적용 모델 {len(cm)}개와 다름(모델 오귀속 유형): {r['chunk_id']}"
                    )
        return err

    return [v_basic, v_verbatim, v_footnotes, v_scope]


def main(out, sub_path=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    pages, atoms = load()
    sub_ids = {
        json.loads(x)["chunk_id"]
        for x in Path(sub_path or out / "chunks_sub400o3p.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if x.strip()
    }
    rows, audit, dropped = build(pages, atoms)
    dst = out / "chunks_tablefacts_af.jsonl"
    if dst.exists():
        dst.unlink()
    errs = publish_jsonl(dst, rows, validators(pages, atoms, sub_ids, dropped))
    with open(out / "tablefacts_af_audit.csv", "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(
            f, fieldnames=["chunk_id", "document_id", "pdf_page", "table", "models", "line", "atom"]
        )
        w.writeheader()
        w.writerows(audit)
    res = {
        "chunks": len(rows),
        "lines": len(audit),
        "models_per_chunk_single": sum(len(r["applicable_models"]) == 1 for r in rows),
        "saved": not errs,
        "error_count": len(errs),
        "errors": errs[:10],
        "file_exists_after_run": dst.exists(),
        "footnote_bodies_dropped": len(dropped),
    }
    (out / "tablefacts_af_report.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 1 if errs else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    sys.exit(main(a[0], a[a.index("--sub") + 1] if "--sub" in a else None))

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
