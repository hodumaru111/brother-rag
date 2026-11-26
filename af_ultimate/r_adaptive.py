"""근거가 충분하면 확장을 중단하는 적응형 Top K(무료 오프라인): 상위 kmin 개로 시작해 질문 핵심어·모델이 덮이면 멈추고, 아니면 kmax 까지 늘린다. 질문 문구 하드코딩 없음(질문 토큰 커버리지·모델 코드만 사용).
입력: r_study --stage run 이 만든 run_*_k8.json (순위순 컨텍스트). 비교: 고정 k5 / 고정 k8 / 적응형(kmin→kmax). 사용: python -m af_ultimate.r_adaptive <r_study 폴더>"""

import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
os.chdir(REPO)
from af_ultimate import ablate as AB
from af_ultimate.assembler import Unit
from af_ultimate.relidx import RelIndex
from af_ultimate.text import MODEL

KMAX = 8  # 적응형 K 상한(주 근거 수). 보충 칸은 이 상한 밖
from brag.generate.store import ChunkStore

STOP = {
    "얼마",
    "어떻게",
    "무엇",
    "어떤",
    "몇",
    "하나요",
    "인가요",
    "있나요",
    "되나요",
    "각각",
    "해야",
    "합니다",
    "경우",
    "대한",
    "관련",
    "통해",
    "사용",
    "방법",
    "위해",
    "어디",
    "언제",
}
JOSA = "은는이가을를의에도로와과만"


def toks(q):
    out = set()
    for w in re.findall(r"[0-9A-Za-z가-힣.%]+", q):
        w2 = w[:-1] if len(w) > 2 and w[-1] in JOSA else w
        if len(w2) >= 2 and w2 not in STOP and not MODEL.fullmatch(w2):
            out.add(w2.lower())
    return out


def covered(qt, text):
    t = text.lower().replace(" ", "")
    return sum(w.replace(" ", "") in t for w in qt) / max(1, len(qt))


def choose_k(question, models, texts, kmin, kmax, theta):
    qt = toks(question)
    for k in range(kmin, kmax + 1):
        union = "\n".join(texts[:k])
        model_ok = all(
            m in union or m[:-2] in union for m in models
        )  # 질문 모델이 근거 본문에 모두 등장
        if k >= len(texts) or (covered(qt, union) >= theta and model_ok):
            return min(
                k, len(texts)
            )  # 근거가 kmin 보다 적으면 실제 개수(선택 K 가 근거 수를 넘지 않게)
    return min(kmax, len(texts))


def main(folder):
    folder = Path(folder)
    miss = [r for r in ("AF_k8", "C0_k8") if not (folder / f"run_{r}.json").is_file()]
    if miss:
        raise SystemExit(
            f"[중단] r_study run 결과 없음: {miss} — 먼저 `r_study --stage run` 을 끝까지 실행하세요 ({folder})"
        )
    rel = RelIndex(WORK, REPO)
    meta_all = AB.load_meta()
    cap = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {(r["set"], r["qid"]): r for r in cap["rows"]}
    store_c0 = ChunkStore.from_jsonl(REPO / "data/processed/chunks_sub400o3p_tf.jsonl")
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    from af_ultimate.ctx121 import load_select
    from af_ultimate.r_study import units_c0

    S = load_select()
    out = {}
    for data, run in (("AF-07d", "AF_k8"), ("C0", "C0_k8")):
        rows = json.load(open(folder / f"run_{run}.json", encoding="utf-8"))
        for theta in (0.6, 0.8, 1.0):
            for kmin in (3, 5):
                tag = f"{data}_adaptive_k{kmin}-{KMAX}_theta{theta}"
                agg = dict.fromkeys(
                    (
                        "n",
                        "tok",
                        "hit",
                        "full",
                        "fh",
                        "fn",
                        "kc",
                        "kn",
                        "sh",
                        "sn",
                        "k",
                        "fin",
                        "sup",
                    ),
                    0,
                )
                kmax_sel = fin_max = over_sel = over_fin = 0
                for r in rows:
                    key = (r["set"], r["qid"])
                    q = byq[key]
                    units = (
                        units_c0(r, store_c0, S)
                        if data == "C0"
                        else [Unit(chunk=rel.ev[i]) for i in r["context"] if i in rel.ev]
                    )
                    # 적응형 K 는 주 근거(top_k_final)에만 적용한다. 보충 칸(사양 행, #121 C 설계)은 K 밖에 따로 붙는다
                    main_u = [u for u in units if u.origin != "extra_row"]
                    supp = [u for u in units if u.origin == "extra_row"]
                    k = choose_k(
                        r["question"],
                        q["models"],
                        [u.chunk.text for u in main_u],
                        kmin,
                        min(KMAX, len(main_u)),
                        theta,
                    )
                    final = main_u[:k] + supp
                    m = AB.measure(
                        q, final, rel, d0, meta_all.get(key, {"cat": "?", "facts": []}), q["models"]
                    )
                    for a, b in (
                        ("tok", "tok_est"),
                        ("hit", "hit_any"),
                        ("full", "full_any"),
                        ("fh", "fact_hit"),
                        ("fn", "facts_n"),
                        ("kc", "kf_cov"),
                        ("kn", "kf_n"),
                        ("sh", "steps_hit"),
                        ("sn", "steps_n"),
                    ):
                        agg[a] += m[b]
                    agg["n"] += 1
                    agg["k"] += k
                    agg["fin"] += len(final)
                    agg["sup"] += len(supp)
                    kmax_sel, fin_max = max(kmax_sel, k), max(fin_max, len(final))
                    over_sel += k > KMAX
                    over_fin += len(final) > KMAX
                n = agg["n"]
                out[tag] = {
                    "configured_kmax": KMAX,
                    "mean_selected_k": round(agg["k"] / n, 2),  # 주 근거 중 선택한 수(≤ kmax)
                    "max_selected_k": kmax_sel,
                    "selected_k_over_kmax_q": over_sel,  # 0 이어야 함(넘으면 구현 결함)
                    "mean_supplemental": round(agg["sup"] / n, 2),
                    "mean_final_context": round(
                        agg["fin"] / n, 2
                    ),  # 주 근거 + 보충 칸(생성 모델에 전달)
                    "max_final_context": fin_max,
                    "final_over_kmax_q(reason=supplemental_rows)": over_fin,
                    "tok_est_per_q": round(agg["tok"] / n, 1),
                    "hit": agg["hit"],
                    "full": agg["full"],
                    "fact": round(agg["fh"] / max(agg["fn"], 1), 4),
                    "key_fact": round(agg["kc"] / max(agg["kn"], 1), 4),
                    "steps": f"{int(agg['sh'])}/{int(agg['sn'])}",
                }
    Path(folder / "r_adaptive.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    for k, v in out.items():
        print(f"{k:34s}", v)


if __name__ == "__main__":
    main(sys.argv[1])

# ruff: noqa: E402  (sys.path 설정 뒤 import)
