"""#105 각주 사이드카(data/footnote_links.jsonl)를 조각 청크 색인(#121 C0) ID 로 재매핑한다 (API·임베딩 0, 원본 사이드카 불변).
원본은 쪽 단위 청크 ID(…:0001)·청크 파일 SHA 에 묶여 있어 조각 청크 색인과 그대로 호환되지 않는다. (문서, 쪽)과 앵커·본문 줄로 조각 청크를 다시 찾는다.
사용: python -m af_ultimate.sidecar_remap <출력 폴더> [--chunks <조각 청크 jsonl>]   — C 담당자가 C0 청크 파일을 주면 같은 명령으로 재생성"""

import hashlib
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate.safeio import publish_jsonl

sq = lambda s: re.sub(r"\s+", "", s)  # noqa: E731
J = lambda p: [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]  # noqa: E731


def body_lines(link, page_text):
    """#105 정의(target_anchor 부터 target_span_chars, 줄 끝까지 완성, 끝의 번호만 있는 줄 제거)와 같은 본문 줄."""
    ls = page_text.split("\n")
    a0 = sq(link["target_anchor"])[:12]
    i = next((k for k in range(len(ls)) if a0 and sq("".join(ls[k : k + 4])).startswith(a0)), None)
    if i is None:
        return None
    joined = "\n".join(ls[i:])
    cut = joined[: max(int(link.get("target_span_chars") or 0), 1)]
    nl = joined.find("\n", len(cut))
    acc = (joined if nl < 0 else joined[:nl]).split("\n")
    while acc and re.fullmatch(r"\s*\d{1,2}\s*", acc[-1]):
        acc.pop()
    return acc


def remap(links, d0_pages, sub_by_page):
    out, errs = [], []
    for x in links:
        sp, tp, doc = x["source_page"], x["target_page"], x["document_id"]
        src = [c for c in sub_by_page.get((doc, sp), []) if sq(x["source_anchor"]) in sq(c["text"])]
        if not src:  # 앵커가 두 조각에 걸치면 앞 20자를 포함하는 조각
            src = [
                c
                for c in sub_by_page.get((doc, sp), [])
                if sq(x["source_anchor"])[:20] in sq(c["text"])
            ]
        target_page = d0_pages.get((doc, tp))
        if target_page is None:
            errs.append(f"{x['link_id']}: D0 target page missing ({doc}, {tp})")
            bl = None
        else:
            bl = body_lines(x, target_page["text"])
        tgt, covered = [], False
        if bl:
            need = [sq(ln) for ln in bl if len(sq(ln)) >= 6] or [sq(ln) for ln in bl if sq(ln)]
            cands = sub_by_page.get((doc, tp), [])
            left = set(range(len(need)))
            while (
                left
            ):  # 탐욕적 최소 덮개: 아직 못 덮은 본문 줄을 가장 많이 담은 조각(동률이면 앞 순번)
                best = max(
                    cands,
                    key=lambda c: (
                        sum(need[i] in sq(c["text"]) for i in left),
                        -int(c["chunk_id"].split(":")[2]),
                    ),
                    default=None,
                )
                gain = {i for i in left if best is not None and need[i] in sq(best["text"])}
                if not gain:
                    break
                tgt.append(best)
                left -= gain
            covered = not left
            tgt.sort(key=lambda c: int(c["chunk_id"].split(":")[2]))
        if not src:
            errs.append(f"{x['link_id']}: 출발 앵커를 조각 청크에서 못 찾음")
        if not tgt or not covered:
            errs.append(f"{x['link_id']}: 각주 본문 줄을 조각 청크가 다 덮지 못함")
        y = dict(x)
        y["source_chunk_ids"] = [c["chunk_id"] for c in src]
        y["target_chunk_ids"] = [c["chunk_id"] for c in tgt]
        y["source_chunk_id"] = y["source_chunk_ids"][0] if src else None
        y["target_chunk_id"] = y["target_chunk_ids"][0] if tgt else None
        y["body_sha256_lines"] = hashlib.sha256("\n".join(bl or []).encode()).hexdigest()
        y["original_ids"] = {
            "source_chunk_id": x["source_chunk_id"],
            "target_chunk_id": x["target_chunk_id"],
        }
        out.append(y)
    return out, errs


def main(out, chunks=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    chunks = Path(chunks or out / "chunks_sub400o3p.jsonl")
    d0 = {
        (c["document_id"], c["page_start"]): c
        for c in J(WORK / "D0-baseline/chunks.jsonl")
        if c["chunk_id"].endswith(":0001")
    }
    sub_by_page = {}
    for c in J(chunks):
        sub_by_page.setdefault((c["document_id"], c["page_start"]), []).append(c)
    links = [x for x in J(REPO / "data/footnote_links.jsonl") if x.get("status") == "VERIFIED"]
    meta0 = json.loads((REPO / "data/footnote_links.meta.json").read_text(encoding="utf-8"))
    rows, errs = remap(links, d0, sub_by_page)
    dst = out / "footnote_links.sub400o3p.jsonl"
    if dst.exists():
        dst.unlink()
    e = publish_jsonl(dst, rows, [lambda _r: errs])
    chunk_sha = hashlib.sha256(chunks.read_bytes()).hexdigest()
    meta = {
        "derived_from_links_sha256": meta0["links_sha256"],
        "derived_from_chunks_sha256": meta0["chunks_sha256"],
        "chunks_file": chunks.name,
        "chunks_sha256": chunk_sha,
        "link_count": len(rows),
        "saved": not e,
        "errors": e[:10],
        "note": "조각 청크 색인용 재매핑. chunks_sha256 가 사용 중인 청크 파일과 다르면 사용하지 말고 재생성(docs/FOOTNOTE_LINKS.md). 원본 사이드카 불변.",
    }
    (out / "footnote_links.sub400o3p.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(
        json.dumps(
            {k: meta[k] for k in ("link_count", "saved", "errors", "chunks_sha256")},
            ensure_ascii=False,
        )
    )
    multi = sum(len(r["target_chunk_ids"]) > 1 for r in rows)
    print("target_chunks>1:", multi, "of", len(rows))
    return 1 if e else 0


if __name__ == "__main__":
    a = sys.argv[1:]
    sys.exit(main(a[0], a[a.index("--chunks") + 1] if "--chunks" in a else None))

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
