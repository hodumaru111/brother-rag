"""C1(C0 + AF 표 사실: 모델 범위·각주 본문·table_row 태그)와 C2(C0 + AF 컨텍스트 기술: 조각 겹침 중복 제거, F08 각주 근거 단위)의 오프라인 구현·비교.
검색(어떤 조각이 선택되는가)은 C0 캡처를 그대로 쓴다 — C1 의 새 표 사실 청크는 임베딩이 없으므로 'C0 가 고른 표 사실 칸'을 같은 쪽·모델 겹침인 AF 표 사실 청크로 대체하는 프록시다(검색 성능 효과는 포함하지 않음).
사용: python -m af_ultimate.c1c2 <C0 capture json> <AF 표 사실 청크 jsonl> <출력 json>"""

import json
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(__import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
from af_ultimate import ablate as AB
from af_ultimate.assembler import Unit
from af_ultimate.ctx121 import load_select
from af_ultimate.relidx import RelIndex
from af_ultimate.rules import classify
from af_ultimate.text import is_subsequence_lines


def dedupe_overlap(units):
    """같은 (문서,쪽)의 다른 근거에 이미 있는 줄(조각 청크 3줄 겹침)을 뒤쪽 근거에서 제거. 정보 손실 없음; 줄이 모두 겹치면 근거 자체를 제거(같은 쪽 다른 근거가 그 줄을 가짐)."""
    seen = defaultdict(set)
    out = []
    for u in units:
        key = (u.chunk.document_id, u.chunk.page_start)
        lines = [ln for ln in u.chunk.text.split("\n")]
        keep = [
            ln
            for ln in lines
            if not (ln.strip() and len(ln.strip()) >= 4 and ln.strip() in seen[key])
        ]
        for ln in lines:
            if ln.strip():
                seen[key].add(ln.strip())
        if not [ln for ln in keep if ln.strip()]:
            continue
        out.append(
            u
            if len(keep) == len(lines)
            else Unit(
                chunk=u.chunk.model_copy(update={"text": "\n".join(keep)}),
                origin=u.origin,
                sources=list(u.sources),
            )
        )
    return out


def f08_units(rel, units, question, models=()):
    """조각 청크에 포함된 AF 원자(줄이 조각에 순서대로 들어 있음)의 #105 검증 각주 본문을 근거 전용 단위로 추가(사양형 질문만, 최대 4개)."""
    c = classify(question)
    if not (c["type"] in ("spec", "compare", "complex") or c["table_footnote"]):
        return units, 0
    by_page = defaultdict(list)
    for a, fl in rel.fn.items():
        if fl and a in rel.ev:
            by_page[(rel.ev[a].document_id, rel.ev[a].page_start)].append(a)
    have = {u.id for u in units}
    add = []
    for u in units:
        for a in by_page.get((u.chunk.document_id, u.chunk.page_start), []):
            if models and not set(models) & set(rel.ev[a].applicable_models):
                continue  # 질문 모델과 무관한 원자의 각주는 넣지 않음(교차 모델 혼입 방지)
            if is_subsequence_lines(rel.ev[a].text, u.chunk.text):
                for f in rel.footnote_units(a):
                    if f.chunk_id not in have and len(f.text) <= 1400:
                        have.add(f.chunk_id)
                        add.append(Unit(chunk=f, origin="footnote", sources=[a]))
    return units + add[:4], len(add[:4])


def main(c0_path, aftf_path, out):
    from brag.generate.store import ChunkStore

    c0 = json.load(open(c0_path, encoding="utf-8"))
    af = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {(r["set"], r["qid"]): r for r in af["rows"]}
    rel = RelIndex(WORK, REPO)
    meta_all = AB.load_meta()
    store = ChunkStore.from_jsonl(REPO / "data/processed/chunks_sub400o3p_tf.jsonl")
    aftf = [json.loads(x) for x in Path(aftf_path).read_text(encoding="utf-8").splitlines()]
    aftf_by_page = defaultdict(list)
    for c in aftf:
        aftf_by_page[(c["document_id"], c["page_start"])].append(c)
    from brag.schemas import Chunk

    S = load_select()
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    agg = defaultdict(lambda: defaultdict(float))
    per = defaultdict(dict)
    for r in c0["rows"]:
        key = (r["set"], r["qid"])
        q = byq[key]
        meta = meta_all.get(key, {"cat": "?", "facts": []})
        queries = [r["question"]] + [s for s in (r.get("subqueries") or "").split(" | ") if s]
        main_units = [Unit(chunk=store.get(i)) for i in r["context"] if store.get(i)]
        old_rows = [store.get(i) for i in r["extra_rows"] if store.get(i)]

        def rows_c0(max_chars=200):
            return [
                Unit(
                    chunk=c.model_copy(
                        update={
                            "text": S.select_lines(
                                c.text,
                                queries,
                                S.simple_tokenize,
                                max_chars=max_chars,
                                head_lines=1,
                            )
                        }
                    ),
                    origin="extra_row",
                )
                for c in old_rows
            ]

        def rows_c1(max_chars):
            out_ = []
            for c in old_rows:
                cands = [
                    a
                    for a in aftf_by_page.get((c.document_id, c.page_start), [])
                    if set(a["applicable_models"]) & (set(q["models"]) or set(c.applicable_models))
                ]
                qt = {t for qq in queries for t in S.simple_tokenize(qq)}
                cands.sort(
                    key=lambda a: -len(qt & set(S.simple_tokenize(a["text"])))
                )  # 같은 쪽 후보 중 질문·하위 검색어와 토큰이 가장 겹치는 표 사실 청크(프록시: 실제는 벡터·BM25 검색)
                for a in cands[:1]:
                    ch = Chunk.model_validate(a)
                    out_.append(
                        Unit(
                            chunk=ch.model_copy(
                                update={
                                    "text": S.select_lines(
                                        ch.text,
                                        queries,
                                        S.simple_tokenize,
                                        max_chars=max_chars,
                                        head_lines=1,
                                    )
                                }
                            ),
                            origin="extra_row",
                        )
                    )
            return out_

        cfgs = {
            "C0": main_units + rows_c0(),
            "C1_afTF_200": main_units + rows_c1(200),
            "C1_afTF_400": main_units + rows_c1(400),
            "C2a_dedupe": dedupe_overlap(main_units) + rows_c0(),
        }
        c2b, n_f = f08_units(rel, dedupe_overlap(main_units), r["question"], q["models"])
        cfgs["C2b_dedupe+F08"] = c2b + rows_c0()
        c12, _ = f08_units(rel, dedupe_overlap(main_units), r["question"], q["models"])
        cfgs["C12_afTF_400+dedupe+F08"] = c12 + rows_c1(400)
        for name, us in cfgs.items():
            m = AB.measure(q, us, rel, d0, meta, q["models"])
            for k in (
                "hit_any",
                "full_any",
                "tok_est",
                "facts_n",
                "fact_hit",
                "kf_n",
                "kf_cov",
                "steps_n",
                "steps_hit",
                "leak_units",
            ):
                agg[name][k] += m[k]
            agg[name]["n"] += 1
            agg[name]["added_footnote_units"] += sum(1 for u in us if u.origin == "footnote")
            per[name][r["qid"]] = (
                m["hit_any"],
                m["full_any"],
                m["fact_hit"],
                m["kf_cov"],
                m["steps_hit"],
            )
    res = {}
    for name, a in agg.items():
        n = a["n"]
        worse = [
            qid for qid, v in per[name].items() if any(v[i] < per["C0"][qid][i] for i in range(5))
        ]
        res[name] = {
            "tok_est_per_q": round(a["tok_est"] / n, 1),
            "hit": int(a["hit_any"]),
            "full": int(a["full_any"]),
            "fact": round(a["fact_hit"] / max(a["facts_n"], 1), 4),
            "key_fact": round(a["kf_cov"] / max(a["kf_n"], 1), 4),
            "steps": f"{int(a['steps_hit'])}/{int(a['steps_n'])}",
            "leak": int(a["leak_units"]),
            "footnote_units_added": int(a["added_footnote_units"]),
            "worse_than_C0_questions": len(worse),
            "worse_qids": worse[:10],
        }
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for k, v in res.items():
        print(f"{k:26s}", v)


if __name__ == "__main__":
    main(*sys.argv[1:4])

# ruff: noqa: E402, B023  (sys.path 후 import; rows_c0/rows_c1 은 같은 반복 안에서만 호출되어 루프 변수 바인딩 문제 없음)
