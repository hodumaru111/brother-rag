"""v3 데이터·색인 무결성 검증 (읽기 전용, API 0). 하나라도 어긋나면 종료 코드 1.

    python -m exp_day5.verify_v3 --base-chunks <기존 청크> --base-index <기존 색인> \
        --v3-chunks <v3 청크> --v3-index <v3 색인> --facts <facts.jsonl> [--tag d1]

[1] 기존 불변: v3 청크 파일의 앞부분이 기존 청크 파일과 바이트까지 같다 / 기존 청크 ID 의 벡터가 기존 색인과 완전히 같다
[2] 색인 메타: 청크 SHA·개수·모델·차원, 배치 안 ID 순서 == 청크 순서
[3] ID·매핑: chunk_id 유일, 신규 청크는 manifest 의 브로슈어 2종뿐, 공식 응답 document_id 매핑(configs), 쪽 범위
[4] 사실↔청크: 사실의 source_chunk_ids 가 실제 청크, 원문 값·각주 문장이 청크 본문에 있음, 단일 모델 청크의 귀속
[5] 범위 밖 모델: 신규 청크 본문에 범위 밖 모델명이 (원문 값 자체가 언급하는 경우 외) 없음
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from brag.config import load_config
from brag.models import TARGET_MODELS

from .facts import DOCS

OUT_OF_SCOPE = re.compile(
    r"(?:DCP-T236|DCP-T436W|DCP-T536DW|MFC-T935DW|HL-L2400D)"
)  # DCP-T720DW 는 각주 "이전 모델" 언급(열 아님)이라 제외


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def load_index(d: Path) -> tuple[dict, dict[str, list[float]], list[str]]:
    meta = json.loads((d / "index_meta.json").read_text(encoding="utf-8"))
    vecs, order = {}, []
    for fn in meta["batch_files"]:
        b = json.loads((d / fn).read_text(encoding="utf-8"))
        for cid, v in zip(b["chunk_ids"], b["vectors"], strict=True):
            vecs[cid] = v
            order.append(cid)
    return meta, vecs, order


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-chunks", type=Path, required=True)
    ap.add_argument("--base-index", type=Path, required=True)
    ap.add_argument("--v3-chunks", type=Path, required=True)
    ap.add_argument("--v3-index", type=Path, required=True)
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--manifest", type=Path, default=Path("data/manifest.json"))
    ap.add_argument("--config", type=Path, required=True)
    ap.add_argument("--tag", default="d1")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    errors: list[str] = []
    rep: dict = {"tag": a.tag}

    base = a.base_chunks.read_bytes()
    v3 = a.v3_chunks.read_bytes()
    rep["base_sha256"] = sha(base)
    rep["v3_sha256"] = sha(v3)
    # [1]
    if not v3.startswith(base):
        errors.append("[1] v3 청크 파일이 기존 청크 바이트로 시작하지 않음")
    rows = [json.loads(ln) for ln in v3.decode("utf-8").splitlines() if ln.strip()]
    n_base = base.count(b"\n")
    new = rows[n_base:]
    rep.update(base_chunks=n_base, new_chunks=len(new), total=len(rows))
    bmeta, bvec, _ = load_index(a.base_index)
    nmeta, nvec, norder = load_index(a.v3_index)
    changed = [
        r["chunk_id"] for r in rows[:n_base] if nvec.get(r["chunk_id"]) != bvec.get(r["chunk_id"])
    ]
    if changed:
        errors.append(f"[1] 기존 청크 벡터가 달라짐/누락 {len(changed)}개: {changed[:3]}")
    rep["base_vectors_identical"] = not changed
    # [2]
    if nmeta["chunks_sha256"] != rep["v3_sha256"]:
        errors.append("[2] 색인 chunks_sha256 != v3 청크 SHA")
    if nmeta["chunk_count"] != len(rows) or norder != [r["chunk_id"] for r in rows]:
        errors.append("[2] 색인 청크 수/순서가 청크 파일과 다름")
    if (
        nmeta["embedding_model"] != "text-embedding-3-small"
        or nmeta["dimension"] != bmeta["dimension"] != 1536
    ):
        errors.append("[2] 임베딩 모델/차원 불일치")
    rep["index"] = {
        k: nmeta.get(k) for k in ("chunk_count", "embedding_model", "dimension", "reused")
    }
    # [3]
    ids = [r["chunk_id"] for r in rows]
    if len(ids) != len(set(ids)):
        errors.append("[3] chunk_id 중복")
    manifest = {
        d["document_id"]: d for d in json.loads(a.manifest.read_text(encoding="utf-8"))["documents"]
    }
    cfg = load_config(a.config)
    dmap = cfg["api"]["document_ids"]
    for doc_id, c in DOCS.items():
        if doc_id not in manifest:
            errors.append(f"[3] manifest 에 {doc_id} 없음")
        if dmap.get(doc_id) != c["response_id"]:
            errors.append(
                f"[3] api.document_ids 매핑 불일치 {doc_id}: {dmap.get(doc_id)} != {c['response_id']}"
            )
    for k in ("inkjet_ko", "laser_ko", "qsg_inkjet_ko", "qsg_laser_ko"):
        if k not in dmap or k not in manifest:
            errors.append(f"[3] 기존 문서 {k} 매핑/manifest 손실")
    if len(set(dmap.values())) != len(dmap):
        errors.append("[3] 응답 document_id 중복")
    for r in new:
        d = r["document_id"]
        if d not in DOCS:
            errors.append(f"[3] 신규 청크가 브로슈어 외 문서: {r['chunk_id']}")
            continue
        m = manifest[d]
        if not (1 <= r["page_start"] <= r["page_end"] <= m["pages"]):
            errors.append(f"[3] 쪽 범위 밖 {r['chunk_id']}")
        if not set(r["applicable_models"]) <= set(m["models"]):
            errors.append(f"[3] 모델 태깅이 manifest 대상 밖 {r['chunk_id']}")
        if any(TARGET_MODELS[x] != r["document_type"] for x in r["applicable_models"]):
            errors.append(f"[3] 계열 불일치 {r['chunk_id']}")
        if (
            r["document_type"] != m["document_type"]
            or r["source_url"] != m["source_url"]
            or r["version"] != m["version"]
        ):
            errors.append(f"[3] manifest 와 메타 불일치 {r['chunk_id']}")
        if not r["chunk_id"].startswith(f"{d}:p{r['page_start']:04d}:"):
            errors.append(f"[3] chunk_id 쪽 불일치 {r['chunk_id']}")
    # [4]
    byid = {r["chunk_id"]: r for r in rows}
    facts = [
        json.loads(ln) for ln in a.facts.read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    rep["facts"] = len(facts)
    if a.tag == "d1":
        fact_chunk_ids = set()
        for f in facts:
            for cid in f["source_chunk_ids"]:
                ch = byid.get(cid)
                if ch is None:
                    errors.append(f"[4] 사실의 청크 없음 {f['fact_id']} -> {cid}")
                    continue
                if ":03" in cid[-5:-2] or cid[-4:-2] == "03":  # 비교 행: 값만 확인
                    if f["value_raw"] not in ch["text"] or f["model"] not in ch["text"]:
                        errors.append(f"[4] 비교 행에 값/모델 없음 {cid} {f['fact_id']}")
                    continue
                fact_chunk_ids.add(cid)
                if f["value_raw"] not in ch["text"]:
                    errors.append(f"[4] 청크에 원문 값 없음 {cid}")
                if ch["applicable_models"] != [f["model"]]:
                    errors.append(
                        f"[4] 사실 청크 모델 태깅 오류 {cid} {ch['applicable_models']} != {f['model']}"
                    )
                for fid, t in f["footnote_texts"].items():
                    if t not in ch["text"]:
                        errors.append(f"[4] 각주 문장 누락 {cid} {fid}")
                if f["footnote_unresolved"]:
                    errors.append(f"[4] 범례 미확인 각주 {cid} {f['footnote_unresolved']}")
                others = {
                    m
                    for m in set(re.findall(r"(?:DCP|MFC|HL)-[A-Z]?\d{3,4}[A-Z]*", ch["text"]))
                    if m != f["model"]
                }
                if others and "블랙 1병 추가 제공" not in f["value_raw"]:
                    errors.append(f"[4] 단일 모델 청크 본문에 다른 모델명 {cid} {sorted(others)}")
        rep["fact_chunks"] = len(fact_chunk_ids)
    # [5]
    leaks = []
    for r in new:
        hit = sorted(set(OUT_OF_SCOPE.findall(r["text"])))
        if hit and "블랙 1병 추가 제공" not in r["text"]:
            leaks.append((r["chunk_id"], hit))
    rep["out_of_scope_mentions_in_new_chunks"] = leaks
    if a.tag == "d1" and leaks:
        errors.append(f"[5] D1 신규 청크에 범위 밖 모델명 {len(leaks)}건: {leaks[:3]}")
    rep["errors"] = errors
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        json.dumps(
            {k: v for k, v in rep.items() if k != "out_of_scope_mentions_in_new_chunks"},
            ensure_ascii=False,
            indent=1,
        )
    )
    print("범위 밖 모델명이 들어간 신규 청크:", len(leaks))
    for e in errors[:30]:
        print("FAIL", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
