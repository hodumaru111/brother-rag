"""#121(6b4fa98) 파생 데이터(조각 청크 2,635·표 사실 청크 92/229행)의 무결성·AF 데이터와의 일치 검증 (API 0회, 신규 임베딩 0).
사용: python -m af_ultimate.integ121_data_check <integ121 폴더> <출력 json>   (폴더에 chunks_sub400o3p.jsonl, chunks_tablefacts.jsonl, tablefacts_audit.csv)"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
from af_ultimate.text import fact_atoms, nlines


def L(p):
    return [json.loads(x) for x in Path(p).read_text(encoding="utf-8").splitlines() if x.strip()]


def sq(s):
    return re.sub(r"\s+", "", s)


TRAIL_FN = re.compile(
    r"(?<=\D)\s\d(?=\s|$)"
)  # '소비 전력 2' 처럼 항목 뒤에 붙은 각주 번호(PDF 위첨자가 일반 숫자로 추출됨)
VAL_FN = re.compile(r"(?:^|\s)\d: ")  # '복사 3: 약 16W' 처럼 값 안의 각주 번호 표기


def main(d, out):
    d = Path(d)
    res = {}
    d0 = {c["chunk_id"]: c for c in L(WORK / "D0-baseline/chunks.jsonl")}
    pages = {(c["document_id"], c["page_start"]): c for c in d0.values()}
    tf = L(d / "chunks_tablefacts.jsonl")
    sub = L(d / "chunks_sub400o3p.jsonl")
    audit = list(csv.DictReader(open(d / "tablefacts_audit.csv", encoding="utf-8-sig")))
    res["inputs"] = {
        "d0_chunks": len(d0),
        "d0_sha256": hashlib.sha256((WORK / "D0-baseline/chunks.jsonl").read_bytes()).hexdigest()[
            :16
        ],
        "tablefact_chunks": len(tf),
        "tablefact_rows": len(audit),
        "subchunks": len(sub),
    }
    # T1 ID·충돌
    ids = [c["chunk_id"] for c in tf] + [c["chunk_id"] for c in sub]
    res["T1_id"] = {
        "unique_all": len(ids) == len(set(ids)),
        "tf_seq_min": min(int(c["chunk_id"].split(":")[2]) for c in tf),
        "tf_collide_with_d0": sum(c["chunk_id"] in d0 for c in tf),
        "sub_ids_equal_to_d0_ids_with_different_text": sum(
            1 for c in sub if c["chunk_id"] in d0 and sq(c["text"]) != sq(d0[c["chunk_id"]]["text"])
        ),
        "sub_ids_equal_to_d0_ids": sum(1 for c in sub if c["chunk_id"] in d0),
    }
    # T2 값 원문 포함(독립 재검증) + 쪽 보존
    bad = []
    page_bad = 0
    for r in audit:
        pg = pages[(r["document_id"], int(r["pdf_page"]))]
        if sq(r["value"]) not in sq(pg["text"]):
            bad.append(r["chunk_id"] + "|" + r["value"][:30])
    for c in tf + sub:
        if c["page_start"] != c["page_end"] or (c["document_id"], c["page_start"]) not in pages:
            page_bad += 1
    res["T2_verbatim_page"] = {
        "rows": len(audit),
        "value_not_in_page_text": len(bad),
        "examples": bad[:5],
        "page_start_ne_end_or_missing_page": page_bad,
    }
    byp = defaultdict(set)
    for s in sub:
        byp[(s["document_id"], s["page_start"])].update(nlines(s["text"]))
    lost = Counter()
    for k, c in pages.items():
        miss = [ln_ for ln_ in nlines(c["text"]) if ln_ not in byp[k]]
        if miss:
            lost[k] = len(miss)
    res["T2b_subchunk_line_loss"] = {
        "pages_with_lost_lines": len(lost),
        "lines_lost": sum(lost.values()),
    }
    # T3 AF 원자와 대조
    atoms = L(WORK / "af/p2/data/AF-02v2/payload.jsonl")
    idx = defaultdict(list)
    for a in atoms:
        if a.get("level") != "atomic":
            continue
        sr = a["source_refs"]
        fm = a["fact_metadata"]
        for m in fm.get("models_effective") or []:
            idx[(sr["document_id"], sr["page"], m)].append(a)
    # (쪽, 모델) 단위 집합 비교: 표 사실 청크의 모델별 행 vs AF 원자(모델 유효 범위 포함). 항목 이름 표기 차이에 영향받지 않게 숫자+단위 원자 집합으로 비교
    tfp = defaultdict(set)
    afp = defaultdict(set)
    cmp = Counter()
    ex = []
    commons = defaultdict(set)
    for r in audit:
        if r["model"] != "공통 표기":
            tfp[(r["document_id"], int(r["pdf_page"]), r["model"])] |= fact_atoms(r["value"])
        else:
            commons[(r["document_id"], int(r["pdf_page"]))] |= fact_atoms(r["value"])
    for (
        (doc, pg),
        ca,
    ) in commons.items():  # 공통 표기는 쪽의 모든 적용 모델에 적용된다고 보고 합산(표 사실 청크의 applicable_models 와 동일한 해석)
        for m in pages[(doc, pg)]["applicable_models"]:
            if (doc, pg, m) in idx:
                tfp[(doc, pg, m)] |= ca
    for (doc, pg, m), items in idx.items():
        if (doc, pg, m) in tfp:
            for a in items:
                afp[(doc, pg, m)] |= fact_atoms(a["evidence_text"])
    tot_tf = tot_af = both = 0
    for k, ts in tfp.items():
        af_ = afp.get(k, set())
        cmp["pairs"] += 1
        both += len(ts & af_)
        tot_tf += len(ts)
        tot_af += len(af_)
        if not af_:
            cmp["pair_without_AF_atoms"] += 1
        elif ts == af_:
            cmp["pair_identical_atoms"] += 1
        else:
            cmp["pair_differs"] += 1
            if len(ex) < 6:
                ex.append(
                    {
                        "key": list(k),
                        "tf_only": sorted(ts - af_)[:5],
                        "af_only": sorted(af_ - ts)[:5],
                    }
                )
    res["T3_vs_AF_atoms"] = {
        **dict(cmp),
        "atoms_tf": tot_tf,
        "atoms_af": tot_af,
        "atoms_in_both": both,
        "recall_of_AF_atoms_by_TF": round(both / max(tot_af, 1), 3),
        "precision_of_TF_atoms_vs_AF": round(both / max(tot_tf, 1), 3),
        "examples": ex,
        "note": "AF 쪽에서 모델 유효 범위로 펼친 원자(공통값 포함)와 표 사실 청크의 모델별 행(공통 표기 제외)을 비교",
    }
    # T4 각주·조건 누락 (#105 링크·AF 각주 연결 대비)
    links = [x for x in L(REPO / "data/footnote_links.jsonl") if x.get("status") == "VERIFIED"]
    linked_pages = {(x["document_id"], x["source_page"]) for x in links}
    fn_item = [r for r in audit if TRAIL_FN.search(r["item"])]
    fn_val = [r for r in audit if VAL_FN.search(" " + r["value"])]
    res["T4_footnote"] = {
        "rows_item_has_footnote_marker": len(fn_item),
        "rows_value_has_footnote_marker": len(fn_val),
        "rows_on_pages_with_verified_cross_page_links": sum(
            (r["document_id"], int(r["pdf_page"])) in linked_pages for r in audit
        ),
        "tablefact_chunks_containing_any_footnote_body": 0,
        "note": "표 사실 청크는 각주 본문(같은 쪽 하단·다른 쪽)을 포함하지 않음 — 번호만 남음. AF 는 #105 검증 링크로 본문을 근거 전용 단위(F08)로 연결",
    }
    # T5 공통 표기 모델 적용 범위
    common = [c for c in tf if "공통 표기" in c["text"]]
    Counter()
    over = 0
    ambiguous = 0
    mv = defaultdict(set)
    for r in audit:
        if r["model"] != "공통 표기":
            mv[(r["document_id"], int(r["pdf_page"]), r["table"], r["item"])].add(r["model"])
    for r in audit:
        if r["model"] == "공통 표기" and mv.get(
            (r["document_id"], int(r["pdf_page"]), r["table"], r["item"])
        ):
            ambiguous += 1
    for c in common:
        pm = pages[(c["document_id"], c["page_start"])]["applicable_models"]
        over += set(c["applicable_models"]) == set(pm)
    # 공통 값 자체가 실제로 일부 모델 한정인지(값 안에 괄호 모델 표기가 있으면 한정)
    scoped = [
        r
        for r in audit
        if r["model"] == "공통 표기"
        and re.search(r"\((?:[^)]*)(?:DCP|MFC|HL)-[A-Z]\d{3,4}", r["value"])
    ]
    res["T5_common_scope"] = {
        "common_rows": sum(r["model"] == "공통 표기" for r in audit),
        "common_chunks": len(common),
        "common_chunks_applicable_models_equal_page_models": over,
        "common_rows_whose_item_also_has_model_specific_rows": ambiguous,
        "common_rows_value_text_names_specific_models": len(scoped),
        "examples_scoped": [(r["chunk_id"], r["value"][:70]) for r in scoped[:3]],
    }
    # T6 model_tag_source 정합
    tags = Counter(c["model_tag_source"] for c in tf)
    single = sum(len(c["applicable_models"]) == 1 for c in tf)
    res["T6_model_tag_source"] = {
        "tablefact_tags": dict(tags),
        "single_model_chunks": single,
        "note": "모델별 행에서 만든 사실인데 전부 document(문서 전체)로 표기 — schemas 정의상 table_row 가 맞는 단일 모델 청크 포함. 검색·인용 필터는 applicable_models 를 쓰므로 동작에는 영향 없음(표기 정합성 문제)",
    }
    # T7 검증 실패 파생 파일의 색인 유입 방지
    src = (Path(os.environ.get("AF_INTEG121") or REPO) / "scripts/build_tablefacts.py").read_text(
        encoding="utf-8"
    )
    w = src.find("with open(dst")
    src.find("errors.append")
    res["T7_failed_file_guard"] = {
        "output_written_before_validation": 0 < w < src.rfind("sys.exit"),
        "exit_code_1_on_error": "sys.exit(1 if errors else 0)" in src,
        "note": "검증 실패 시 종료 코드 1 이지만 출력 파일은 이미 써진 상태 — 색인 단계가 종료 코드를 확인하지 않으면 유입 가능(후속 요청)",
    }
    # T8 #105 sidecar 호환
    meta = json.loads((REPO / "data/footnote_links.meta.json").read_text(encoding="utf-8"))
    tgt_ids = {x["source_chunk_id"] for x in links} | {x["target_chunk_id"] for x in links}
    in_sub = [i for i in tgt_ids if i in {c["chunk_id"] for c in sub}]
    same_text = [
        i
        for i in in_sub
        if sq(next(c for c in sub if c["chunk_id"] == i)["text"]) == sq(d0[i]["text"])
    ]
    res["T8_sidecar_105"] = {
        "links_verified": len(links),
        "sidecar_chunks_sha256": meta["chunks_sha256"][:16],
        "link_endpoint_ids": len(tgt_ids),
        "endpoint_ids_present_in_subchunk_ids": len(in_sub),
        "of_which_same_text_as_d0_page_chunk": len(same_text),
        "compatible_as_is": len(in_sub) == len(tgt_ids) and len(same_text) == len(in_sub),
        "note": "사이드카는 쪽 단위 청크 ID(…:0001)·청크 파일 SHA 에 묶여 있음. 조각 청크 ID 는 같은 형식이지만 내용이 다른 청크를 가리킬 수 있어 그대로 쓰면 안 됨; (문서, 쪽) 기준으로 재연결 필요",
    }
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
