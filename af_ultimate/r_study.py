"""로컬 리랭킹 적용 후 정확도 회귀 분석(요인 분리) — 무료 오프라인(API·신규 임베딩 0). 실제 cross-encoder(BAAI/bge-reranker-v2-m3, CPU)를 쓰고 (질문,청크) 점수를 디스크에 캐시해 K·AF 변형이 같은 점수를 공유한다.
실험(변경 변수 1개씩): R0 k5_mx 원본 / R1 같은 재정렬+Top8 / R2 +Top10 / R3 적응형 Top K(Top8 위 F12 신뢰 규칙, 근거 충분 시 중단) / R4~R6 재정렬+AF BAL·LITE·ACC / R7 F08~F13 개별 제거·추가.
사용: python -m af_ultimate.r_study <출력 폴더> [--stage run|analyze]"""

import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
os.environ.setdefault("OPENAI_API_KEY", "offline-dummy-credential")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.chdir(REPO)
if os.environ.get(
    "AF_RR_SITE"
):  # (선택) torch·sentence-transformers 격리 설치 폴더. 뒤에 붙여 기존 패키지 우선
    sys.path.append(os.environ["AF_RR_SITE"])
from af_ultimate import ablate as AB
from af_ultimate import capture as CP
from af_ultimate import evalsets, hfcache
from af_ultimate import rr_status as RS
from af_ultimate.assembler import Assembler, Unit
from af_ultimate.ctx121 import load_select
from af_ultimate.live import r_overrides
from af_ultimate.procmem import rss_mb
from af_ultimate.relidx import RelIndex

HF: dict = {}  # run() 에서 hfcache.resolve() 결과로 채움(경로 하드코딩 없음)
BAL = {"F08", "F09", "F10", "F11", "F12", "F13"}
RNAME = {"BAL": "R4_BAL", "LITE": "R5_LITE", "ACC": "R6_ACC"}
FLAGS = {
    "BAL": (BAL, "balanced"),
    "LITE": ({"F10", "F12", "F13"}, "lite"),
    "ACC": (BAL, "accuracy"),
}


class CachedModel:
    """실제 CrossEncoder 를 감싸 (질문,본문) 점수를 디스크에 캐시. 첫 계산 시간도 기록."""

    def __init__(self, model, path):
        self.m, self.path = model, Path(path)
        self.cache = (
            json.loads(self.path.read_text(encoding="utf-8")) if self.path.is_file() else {}
        )
        self.calls, self.secs, self.pairs = 0, 0.0, 0

    def predict(self, pairs, batch_size=8, show_progress_bar=False):
        keys = [hashlib.sha256((q + "\0" + t).encode("utf-8")).hexdigest() for q, t in pairs]
        todo = [i for i, k in enumerate(keys) if k not in self.cache]
        if todo:
            t0 = time.perf_counter()
            sc = self.m.predict(
                [pairs[i] for i in todo], batch_size=batch_size, show_progress_bar=False
            )
            self.secs += time.perf_counter() - t0
            self.pairs += len(todo)
            for i, s in zip(todo, sc, strict=True):
                self.cache[keys[i]] = float(s)
        self.calls += 1
        return [self.cache[k] for k in keys]

    def save(self):
        self.path.write_text(json.dumps(self.cache), encoding="utf-8")


def make_pipe(kind, k, rerank=True, shared=None):
    import af_generation_eval as AF

    from brag.config import load_config
    from brag.generate.llm import FakeBackend, LLMClient
    from brag.generate.store import ChunkStore
    from brag.pipeline import RagPipeline, build_retriever

    if kind == "C0":
        cfg = load_config(
            REPO / "configs/experiments/B_hybrid_minmax_v10_sub400o3p_tf_xrr20_k5_mx.yaml"
        )
        store = ChunkStore.from_jsonl(REPO / "data/processed/chunks_sub400o3p_tf.jsonl")
        if not rerank:
            cfg["optimization"].pop("local_rerank", None)
    else:
        cfg = r_overrides(load_config(AF.BASE), rerank)
        ch, ix, _ = AF.ARMS["AF-07d"]
        cfg["data"]["chunks"], cfg["data"]["index_dir"] = str(ch), str(ix)
        store = AF.validate_arm("AF-07d")
    cfg["top_k_final"] = k
    if rerank and HF.get("hub"):
        cfg["optimization"]["local_rerank"]["cache_dir"] = HF["hub"]
    pipe = RagPipeline(
        cfg,
        retriever=build_retriever(cfg),
        store=store,
        llm=LLMClient(cfg, backend=FakeBackend(lambda u: "mock [1].")),
    )
    if rerank and shared is not None:
        pipe.local_reranker.model = shared
    return pipe, store


def run_variant(kind, k, rerank, items, shared):
    from brag.runtime import Deadline
    from brag.schemas import Stage

    pipe, store = make_pipe(kind, k, rerank, shared)
    order, secs = {}, []
    if pipe.local_reranker:
        orig = pipe.local_reranker.rerank

        def spy(q, ch):
            t0 = time.perf_counter()
            out = orig(q, ch)
            secs.append(time.perf_counter() - t0)
            order[q] = [c.chunk_id for c in out]
            return out

        pipe.local_reranker.rerank = spy
    rows = []
    status = Counter()
    for it in items:
        tr = {}
        res = pipe.answer(it["question"], Deadline(900), tr)
        st, why = RS.classify(tr, rerank, k)
        status[st] += 1
        if (
            st == RS.FAILED
        ):  # 실제 실패(검색 순위 fallback)를 재정렬 결과로 쓰지 않는다 → 명시적 중단
            raise SystemExit(f"[중단] 로컬 리랭커 실패(fallback) qid={it['qid']} ({why})")
        final = next(
            (
                res.retrieval[s]
                for s in (Stage.RERANK, Stage.HYBRID, Stage.VECTOR, Stage.BM25)
                if s in res.retrieval
            ),
            [],
        )
        rows.append(
            {
                "set": it["set"],
                "qid": it["qid"],
                "question": it["question"],
                "groups": it["groups"],
                "models": list(res.detected_models),
                "context": tr.get("context", []),
                "extra_rows": tr.get("extra_rows", []),
                "search_ranked": tr.get("search_ranked", []),
                "ranked": [h.chunk_id for h in sorted(final, key=lambda h: h.rank)],
                "rr_order": order.get(it["question"]),
                "subqueries": res.rewritten_query,
                "rr_ok": tr.get("local_rerank_ok"),
                "rr_status": st,
                "rr_skip_reason": why,
                "n_candidates": len(tr["candidates"]) if "candidates" in tr else None,
                "coverage_added": tr.get(
                    "coverage_added"
                ),  # 문서별 보강 근거(into_context 면 자리 교체, 개수 불변)
                "k_final": tr.get(
                    "k_final", k
                ),  # 파이프라인이 실제 쓴 주 근거 수(adaptive_k 면 문항별)
                "slots": tr.get("model_slots_added", []),
            }
        )
    return rows, store, secs, dict(status)


def page(c):
    d, p, _ = c.rsplit(":", 2)
    return d, int(p[1:])


def first_gold_rank(ids, groups):
    gp = {(g[0], g[1]) for grp in groups for g in grp}
    return next((n for n, c in enumerate(ids, 1) if page(c) in gp), None)


def _arg(flag):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else None


def _r(x):
    return None if x is None else round(x)


def run(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    CP.install_replay()
    items, _ = CP.load_items()
    fake = (
        "--fake-reranker" in sys.argv
    )  # 합성 재정렬기(토큰 겹침, 측정 아님) — 실제 모델 없는 PC 에서 흐름만 점검
    hybrid_only = (
        "--hybrid-only" in sys.argv
    )  # 실제 cross-encoder 를 이 PC 에서 못 쓸 때(앱 제어 정책으로 torch DLL 차단): 재정렬 없이 하이브리드 순서로 같은 K·AF 변형만 분석
    if hybrid_only:
        shared, meta = (
            None,
            {
                "reranker": "NONE (hybrid order) — R 이름의 변형은 재정렬 없는 대용(stand-in)",
                "model_load_s": None,
            },
        )
    elif fake:
        from af_ultimate.rerank_fake import FakeCrossEncoderReranker
        from brag.retrieve import cross_rerank as CR

        CR.CrossEncoderReranker = FakeCrossEncoderReranker
        shared, meta = None, {"reranker": "FAKE (합성 토큰 겹침 — 실제 성능 측정 아님)"}
    else:
        h = hfcache.resolve(_arg("--hf-cache"))
        if h["status"] != "OK":
            print(json.dumps(h, ensure_ascii=False))
            raise SystemExit(2)  # BLOCKED: 모델 캐시 없음(내려받지 않음)
        HF.update(h)
        from sentence_transformers import CrossEncoder

        t0 = time.perf_counter()
        real = CrossEncoder(
            hfcache.MODEL,
            device="cpu",
            max_length=512,
            local_files_only=True,
            cache_folder=h["hub"],
        )
        load_s = time.perf_counter() - t0
        shared = CachedModel(real, out / "rerank_scores.json")
        meta = {
            "reranker": "BAAI/bge-reranker-v2-m3 (cpu)",
            "model_load_s": round(load_s, 1),
            "rss_mb_after_load": _r(rss_mb()),
            "hf_cache": {k: h[k] for k in ("source", "hub")},
        }
    meta["eval_profile"] = evalsets.profile_name()
    meta["items"], meta["items_digest"] = len(items), evalsets.items_digest(items)
    runs = {}
    for name, kind, k, rr in (
        ("C0_k5", "C0", 5, True),
        ("C0_k8", "C0", 8, True),
        ("C0_k10", "C0", 10, True),
        ("C0_nr_k5", "C0", 5, False),
        ("AF_k5", "AF", 5, True),
        ("AF_k8", "AF", 8, True),
        ("AF_nr_k5", "AF", 5, False),
    ):
        t0, c0_ = time.perf_counter(), time.process_time()
        rows, _, secs, status = run_variant(kind, k, rr and not hybrid_only, items, shared)
        if shared:
            shared.save()
        runs[name] = rows
        meta[name] = {
            "wall_s": round(time.perf_counter() - t0),
            "cpu_s": round(time.process_time() - c0_),
            "rss_mb": _r(rss_mb()),
            "rr_status": status,  # 실제 실행(ok)과 정상 생략(skipped_*)을 분리. 지연은 실제 실행만 집계
            "rerank_calls": len(secs),
            "rerank_ms_mean": round(1000 * sum(secs) / max(1, len(secs)), 1),
            "rerank_ms_p95": round(1000 * sorted(secs)[int(0.95 * len(secs))], 1) if secs else None,
        }
        print(name, meta[name], flush=True)
        (out / f"run_{name}.json").write_text(
            json.dumps(rows, ensure_ascii=False), encoding="utf-8"
        )
    if shared:
        meta["pairs_scored"], meta["scoring_secs"] = shared.pairs, round(shared.secs, 1)
    meta["rss_mb_end"] = _r(rss_mb())
    (out / "run_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def units_c0(r, store, S, max_chars=200):
    """C0 생성 근거 = 주 근거(top_k_final) + 사양 행 보충 칸(extra_rows, 줄 선택으로 max_chars 이하).
    local_rerank 구성에서는 파이프라인 trace.context 에 보충 칸 ID 도 들어 있으므로 주 근거에서 빼고 보충 칸으로 한 번만 넣는다
    (이전 구현은 보충 칸을 전문으로 한 번 + 줄 선택본으로 한 번, 두 번 셌다)."""
    qs = [r["question"]] + [s for s in (r.get("subqueries") or "").split(" | ") if s]
    extra = set(r["extra_rows"])
    us = [Unit(chunk=store.get(i)) for i in r["context"] if i not in extra and store.get(i)]
    for i in r["extra_rows"]:
        c = store.get(i)
        if c:
            us.append(
                Unit(
                    chunk=c.model_copy(
                        update={
                            "text": S.select_lines(
                                c.text, qs, S.simple_tokenize, max_chars=max_chars, head_lines=1
                            )
                        }
                    ),
                    origin="extra_row",
                )
            )
    return us


DEFINITIONS = {
    "hybrid_Hit@K/Full@K": "검색 단계: 하이브리드 검색 순위(search_ranked) 상위 K개 청크의 정답 쪽(page) 포함 여부(조립·압축 전). Hit=정답 그룹 중 하나라도, Full=모두",
    "after_rerank_Hit@K": "리랭커 순서(rr_order) 상위 K개 기준 같은 정의. 하이브리드 전용 모드에서는 리랭커가 아니라 최종 단계 재배치 효과",
    "variants.hit/full/fact/key_fact/steps": "최종 컨텍스트 단계: 조립(AF)·압축·인용 앵커 반영 후 실제 모델에 전달되는 근거 단위 기준. 검색 단계 값과 다를 수 있다(쪽 단위 근거 합치기·dedup·모델 슬롯 때문)",
    "gold_drop_rate_full": "후보 Hit@20 대비 최종 컨텍스트에서 Full을 잃은 비율",
    "주의": "위 지표는 내부 근거 지표이며 공식 Evidence 점수가 아니다. 최신 평가 기준에서는 근거가 있는 문항의 부당 거부는 Evidence 0점으로 따로 채점해야 한다",
}


def analyze(out):
    from brag.generate.store import ChunkStore

    out = Path(out)
    print(
        "RERANKER:",
        json.loads((out / "run_meta.json").read_text(encoding="utf-8")).get("reranker")
        if (out / "run_meta.json").is_file()
        else "?",
    )
    need = ["C0_k5", "C0_k8", "C0_k10", "C0_nr_k5", "AF_k5", "AF_k8", "AF_nr_k5"]
    miss = [n for n in need if not (out / f"run_{n}.json").is_file()]
    if miss:  # run 단계가 중간에 멈춘 경우 연쇄 KeyError 대신 원인을 알린다
        raise SystemExit(
            f"[중단] run 결과 없음: {miss} — 먼저 `--stage run` 을 끝까지 실행하세요 ({out})"
        )
    runs = {
        p.stem[4:]: json.loads(p.read_text(encoding="utf-8"))
        for p in out.glob("run_*.json")
        if p.stem != "run_meta"
    }
    rel = RelIndex(WORK, REPO)
    meta_all = AB.load_meta()
    cap = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {(r["set"], r["qid"]): r for r in cap["rows"]}
    S = load_select()
    store_c0 = ChunkStore.from_jsonl(REPO / "data/processed/chunks_sub400o3p_tf.jsonl")
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    res = {"decomposition": {}, "variants": {}, "definitions": DEFINITIONS}
    # --- 요인 분해(검색 후보 → 재정렬 → Top K 절단), 데이터별 ---
    for data, _base, rr in (
        ("C0(조각 청크)", "C0_nr_k5", "C0_k5"),
        ("AF-07d(쪽 단위)", "AF_nr_k5", "AF_k5"),
    ):
        rows_r = runs[rr]
        n = len(rows_r)
        dec = {"n": n, "rr_status": dict(Counter(q.get("rr_status", "legacy") for q in rows_r))}
        # 재정렬 '효과'(순위 변화)는 실제 실행(ok) 문항만의 지표다. 정상 생략 문항은 검색 순위가 그대로라 아래 전체 지표에는 남는다
        dec["rerank_effect_n"] = sum(q.get("rr_status") == "ok" for q in rows_r)
        for k in (5, 8, 20):
            h = f = 0
            for q in rows_r:
                pages = [page(c) for c in q["search_ranked"][:k]]
                sat = [any(p in {(g[0], g[1]) for g in grp} for p in pages) for grp in q["groups"]]
                h += any(sat)
                f += all(sat)
            dec[f"hybrid_Hit@{k}"], dec[f"hybrid_Full@{k}"] = h, f
        mrr_b = mrr_a = moved_out5 = moved_in5 = 0
        for q in rows_r:
            fb = first_gold_rank(q["search_ranked"][:20], q["groups"])
            fa = first_gold_rank((q["rr_order"] or q["ranked"])[:20], q["groups"])
            mrr_b += 1 / fb if fb else 0
            mrr_a += 1 / fa if fa else 0
            moved_out5 += bool(fb and fb <= 5 and (not fa or fa > 5))
            moved_in5 += bool(fa and fa <= 5 and (not fb or fb > 5))
        for k in (5, 8):
            h = f = 0
            for q in rows_r:
                pages = [page(c) for c in (q["rr_order"] or q["ranked"])[:k]]
                sat = [any(p in {(g[0], g[1]) for g in grp} for p in pages) for grp in q["groups"]]
                h += any(sat)
                f += all(sat)
            dec[f"after_rerank_Hit@{k}"], dec[f"after_rerank_Full@{k}"] = h, f
        dec.update(
            {
                "MRR@20_before_rerank": round(mrr_b / n, 4),
                "MRR@20_after_rerank": round(mrr_a / n, 4),
                "gold_pushed_out_of_top5_by_rerank": moved_out5,
                "gold_pulled_into_top5_by_rerank": moved_in5,
            }
        )
        res["decomposition"][data] = dec
    # --- 컨텍스트 변형 지표 ---
    agg = defaultdict(lambda: defaultdict(float))
    per = defaultdict(dict)

    def add(name, q, us, meta, models):
        m = AB.measure(q, us, rel, d0, meta, models)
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
        # 'Gold 페이지 전체 본문 대비' 압축·절단 손실: 정답 쪽 전체 텍스트에 있던 핵심 사실이 컨텍스트에 남았는가
        agg[name]["fact_hit_gold"] += m["fact_hit_gold"]
        per[name][q["qid"] + q["set"]] = (
            m["hit_any"],
            m["full_any"],
            m["fact_hit"],
            m["kf_cov"],
            m["steps_hit"],
        )

    for r in runs["C0_k5"]:
        key = (r["set"], r["qid"])
        q = byq[key]
        meta = meta_all.get(key, {"cat": "?", "facts": []})
        for name in ("C0_k5", "C0_k8", "C0_k10", "C0_nr_k5"):
            rr = next(x for x in runs[name] if (x["set"], x["qid"]) == key)
            add(
                "R0_k5mx"
                if name == "C0_k5"
                else {"C0_k8": "R1_top8", "C0_k10": "R2_top10", "C0_nr_k5": "R0_noRerank_k5"}[name],
                q,
                units_c0(rr, store_c0, S),
                meta,
                q["models"],
            )
    for tag, runname in (("k5", "AF_k5"), ("k8", "AF_k8"), ("nr", "AF_nr_k5")):
        for r in runs[runname]:
            key = (r["set"], r["qid"])
            q = byq[key]
            meta = meta_all.get(key, {"cat": "?", "facts": []})
            base = [rel.ev[i] for i in r["context"] if i in rel.ev]
            cands = [
                rel.ev[i]
                for i in (r["rr_order"] or r["ranked"])
                if i in rel.ev and i not in set(r["context"])
            ]
            add(f"AF-none_{tag}", q, [Unit(chunk=c) for c in base], meta, q["models"])
            if tag == "k5" or tag == "nr":
                for fn, (flags, pre) in FLAGS.items():
                    add(
                        (RNAME[fn] if tag == "k5" else fn + "_noRerank"),
                        q,
                        Assembler(rel, flags, pre)
                        .assemble(r["question"], r["models"], base, cands)
                        .units,
                        meta,
                        q["models"],
                    )
            if tag == "k5":  # R7: BAL 에서 기술 하나씩 제거 / 아무것도 없는 상태에서 하나씩 추가
                for f in sorted(BAL):
                    add(
                        f"R7_BAL-minus-{f}",
                        q,
                        Assembler(rel, BAL - {f}, "balanced")
                        .assemble(r["question"], r["models"], base, cands)
                        .units,
                        meta,
                        q["models"],
                    )
                    add(
                        f"R7_none-plus-{f}",
                        q,
                        Assembler(rel, {f}, "balanced")
                        .assemble(r["question"], r["models"], base, cands)
                        .units,
                        meta,
                        q["models"],
                    )
            if (
                tag == "k8"
            ):  # R3 적응형 Top K: Top8 에서 F12 신뢰 규칙(+F13 검증)으로 근거 충분 시 확장 중단
                for pre in ("balanced", "accuracy", "lite"):
                    add(
                        f"R3_adaptive_{pre}",
                        q,
                        Assembler(rel, {"F12", "F13"}, pre)
                        .assemble(r["question"], r["models"], base, cands)
                        .units,
                        meta,
                        q["models"],
                    )
    for name, a in agg.items():
        n = a["n"]
        res["variants"][name] = {
            "n": int(n),
            "tok_est_per_q": round(a["tok_est"] / n, 1),
            "hit": int(a["hit_any"]),
            "full": int(a["full_any"]),
            "gold_drop_rate_full": round(1 - a["full_any"] / n, 4),
            "fact": round(a["fact_hit"] / max(a["facts_n"], 1), 4),
            "key_fact": round(a["kf_cov"] / max(a["kf_n"], 1), 4),
            "steps": f"{int(a['steps_hit'])}/{int(a['steps_n'])}",
            "leak": int(a["leak_units"]),
        }
    ref = {
        "R1_top8": "R0_k5mx",
        "R2_top10": "R0_k5mx",
        "R0_noRerank_k5": "R0_k5mx",
        "R4_BAL": "AF-none_k5",
        "R5_LITE": "AF-none_k5",
        "R6_ACC": "AF-none_k5",
        "BAL_noRerank": "AF-none_nr",
        "LITE_noRerank": "AF-none_nr",
        "ACC_noRerank": "AF-none_nr",
        "AF-none_k5": "AF-none_nr",
        "AF-none_k8": "AF-none_k5",
        "R3_adaptive_balanced": "AF-none_k8",
        "R3_adaptive_accuracy": "AF-none_k8",
        "R3_adaptive_lite": "AF-none_k8",
    }
    for f in sorted(BAL):
        ref[f"R7_BAL-minus-{f}"] = "R4_BAL"
        ref[f"R7_none-plus-{f}"] = "AF-none_k5"
    for name, rname in ref.items():
        if name in per and rname in per:
            a, b = per[name], per[rname]
            res["variants"][name]["vs"] = rname
            res["variants"][name]["worse"] = sum(
                1 for k in a if any(a[k][i] < b[k][i] for i in range(5))
            )
            res["variants"][name]["better"] = sum(
                1
                for k in a
                if any(a[k][i] > b[k][i] for i in range(5))
                and not any(a[k][i] < b[k][i] for i in range(5))
            )
    (out / "r_study.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    print(json.dumps(res["decomposition"], ensure_ascii=False, indent=1))
    for k, v in res["variants"].items():
        print(f"{k:24s}", {a: b for a, b in v.items() if a != "n"})


if __name__ == "__main__":
    stage = sys.argv[sys.argv.index("--stage") + 1] if "--stage" in sys.argv else "run"
    (run if stage == "run" else analyze)(sys.argv[1])

# ruff: noqa: E402, B023  (sys.path 설정 뒤 import)
