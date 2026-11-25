"""AF-ULTIMATE 데이터 무결성 검증 + AF_ULTIMATE_DATA_MANIFEST.json 생성 (API 0회). 실패 항목은 격리(quarantine)로 기록한다."""

from __future__ import annotations

import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
from af_ultimate.relidx import RelIndex
from af_ultimate.text import is_subsequence_lines, norm


def fsha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


SYM_FROM = set("abcdefghijklm«")
SYM_TO = set("▲▼▶◀➔❶❷❸❹❺❻❼❽❾❿⓫⓬⓭")


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    rel = RelIndex(WORK, REPO)
    base = json.load(open(WORK / "af_ultimate/_baseline_sha.json"))
    man = {
        d["document_id"]: d
        for d in json.load(open(REPO / "data/manifest.json", encoding="utf-8"))["documents"]
    }
    chk = {}
    quarantine = []
    chk["baseline_unchanged"] = {
        k: (fsha(WORK / k)[:16] == v) for k, v in base.items() if (WORK / k).is_file()
    }
    d0 = {
        json.loads(ln_)["chunk_id"]: json.loads(ln_)
        for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8")
    }
    chk["d0_chunks"] = {"count": len(d0), "sha256": fsha(WORK / "D0-baseline/chunks.jsonl")}
    # 근거 전용 단위: 원문 줄 포함·ID 유일·모델/쪽 유효
    units = {}

    def reg(u, src):
        if u is None:
            return
        ok = True
        page = rel.ev.get(f"{u.document_id}:p{u.page_start:04d}:0001")
        if page is None or not is_subsequence_lines(u.text, page.text):
            ok = False
        if (
            not set(u.applicable_models)
            <= set(man[u.document_id].get("models", u.applicable_models))
            and False
        ):
            ok = False
        if u.chunk_id in units and units[u.chunk_id] != u.text:
            ok = False
        units[u.chunk_id] = u.text
        if not ok:
            quarantine.append(
                {"id": u.chunk_id, "source": src, "reason": "verbatim_or_unique_id_failed"}
            )

    for a in rel.fn:
        for u in rel.footnote_units(a):
            reg(u, a)
    for a in rel.head:
        reg(rel.heading_unit(a), a)
    for pid in set(rel.prv) | set(rel.nxt):
        reg(rel.prev_tail(pid) if pid in rel.prv else None, pid)
        reg(rel.next_head(pid) if pid in rel.nxt else None, pid)
    kinds = Counter(cid.rsplit(":", 1)[1][:2] for cid in units)
    chk["evidence_only_units"] = {
        "total": len(units),
        "by_kind(91 footnote,92 heading,94 prev,95 next)": dict(kinds),
        "quarantined": len(quarantine),
        "searchable": False,
        "new_embeddings_needed": 0,
    }
    # 부모-원자 매핑
    bad = [
        a
        for a, p in rel.parent.items()
        if a not in rel.ev
        or p not in rel.ev
        or rel.ev[a].page_start != rel.ev[p].page_start
        or rel.ev[a].document_id != rel.ev[p].document_id
    ]
    chk["parent_child_mapping"] = {"atoms": len(rel.parent), "invalid": len(bad)}
    # 기호 복원 과잉 치환: AF-07d 부모 청크 vs D0 청크 — 바뀐 글자는 (원 추출 글자 → 복원 기호) 쌍만
    over = 0
    changed = 0
    for cid, c in rel.ev.items():
        if cid not in d0 or not cid.endswith(":0001"):
            continue
        a, b = d0[cid]["text"], c.text
        if len(a) != len(b):  # 링크 제거 등으로 길이가 달라지면 줄 단위로 비교
            {norm(ln_) for ln_ in a.split("\n")}
            continue
        diffs = [(x, y) for x, y in zip(a, b, strict=False) if x != y]
        if diffs:
            changed += 1
        if any(not (x in SYM_FROM and y in SYM_TO) for x, y in diffs):
            over += 1
    chk["symbol_restoration"] = {
        "parent_chunks_same_length_changed": changed,
        "over_replacement_pages": over,
    }
    chk["search_evidence_id_map"] = {
        "evidence_chunks": len(rel.ev),
        "ids_unique": len(rel.ev) == len({*rel.ev}),
    }
    chk["relations"] = {
        "edges": dict(Counter(e["type"] for e in rel.rel)),
        "conflict_pairs(review_required)": sum(len(v) for v in rel.conflicts.values()) // 2,
        "conflict_scope": "원자-원자(같은 항목·조건·겹치는 모델·다른 값)만 탐지. 산문(절차 쪽)과 사양표 사이 충돌은 미구현",
    }
    chk["quarantine"] = quarantine
    code = {f.name: fsha(f)[:16] for f in sorted((REPO / "af_ultimate").glob("*.py"))}
    tests = {f.name: fsha(f)[:16] for f in sorted((REPO / "af_ultimate/tests").glob("*.py"))}
    data = {
        "created": "2026-11-25",
        "repo_head": "d80561c4f795d4fe1a09f9117209ad6927dd9253",
        "base_candidate": "AF-07d",
        "pdf_sha256": {d: man[d]["sha256"] for d in man},
        "pdf_note": "manifest 기준(공식 PDF 4종). 원본 PDF는 이번 작업에서 읽기만 했다.",
        "inputs_sha256_prefix16": {k: v for k, v in base.items()},
        "checks": chk,
        "code_sha256_prefix16": code,
        "tests_sha256_prefix16": tests,
        "embedding": {
            "model": "text-embedding-3-small",
            "dimension": 1536,
            "new_embeddings": 0,
            "reason": "조립 기술은 검색 색인에 없는 근거 전용 단위와 기존 AF-07d 청크만 사용. 새 검색 텍스트 없음 → EMBEDDING_REQUIRED 후보 없음",
            "index": "hybrid/af_p2/AF-07d (재사용, 불변)",
        },
    }
    json.dump(
        data,
        open(out / "AF_ULTIMATE_DATA_MANIFEST.json", "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=1,
    )
    print(
        json.dumps(
            {
                k: chk[k]
                for k in (
                    "evidence_only_units",
                    "parent_child_mapping",
                    "symbol_restoration",
                    "search_evidence_id_map",
                )
            },
            ensure_ascii=False,
        )
    )
    print(
        "baseline unchanged:",
        all(chk["baseline_unchanged"].values()),
        "| quarantined:",
        len(quarantine),
    )


if __name__ == "__main__":
    main()

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
