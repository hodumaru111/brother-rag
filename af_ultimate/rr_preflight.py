"""실제 로컬 Cross-Encoder 사전 점검(API 0·신규 다운로드 0). 하나라도 실패하면 종료코드 1 — 하이브리드로 대체하지 않는다.
사용: python -m af_ultimate.rr_preflight [출력 json] [--hf-cache DIR]  (종료코드 0 PASS / 1 FAIL / 2 BLOCKED)
점검: torch·sentence-transformers 로드, 로컬 모델 캐시(local_files_only), 점수 방향 sanity, #122 k5_mx 설정과 값 일치, 지연·메모리·CPU 기록."""

import json
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO / "src"), str(REPO)]
SAMPLE = (
    "프린터 용지 걸림은 어떻게 해결하나요?",
    [
        "용지가 걸리면 전원을 끄고 뒤쪽 덮개를 열어 걸린 용지를 천천히 제거합니다.",
        "토너 카트리지는 약 3,000매 출력 후 교체합니다.",
        "무선 LAN 설정은 제어판의 네트워크 메뉴에서 변경할 수 있습니다.",
    ],
)


def main(out=None, hf_cache=None):
    from af_ultimate import hfcache
    from af_ultimate.live import LOCAL_RERANK_K5MX
    from af_ultimate.procmem import snapshot

    res = {"checks": {}, "config": LOCAL_RERANK_K5MX}
    c = res["checks"]
    h = hfcache.resolve(
        hf_cache, LOCAL_RERANK_K5MX["model"]
    )  # torch 를 불러오기 전에 캐시부터 확인(내려받지 않음)
    res["hf_cache"] = h
    if h["status"] != "OK":
        res["status"] = "BLOCKED"
        res["error"] = h["reason"]
        return _finish(res, out)
    try:
        import sentence_transformers as st
        import torch

        c["import"] = True
        res["versions"] = {"torch": torch.__version__, "sentence_transformers": st.__version__}
        res["torch_threads"] = torch.get_num_threads()
    except BaseException as e:  # noqa: BLE001 - DLL 차단(OSError)·미설치 모두 명시적 실패
        c["import"] = False
        res["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return _finish(res, out)
    from brag.retrieve.cross_rerank import CrossEncoderReranker

    cfg = LOCAL_RERANK_K5MX
    m0, t0, c0 = snapshot(), time.perf_counter(), time.process_time()
    try:
        rr = CrossEncoderReranker(
            model=cfg["model"],
            candidate_k=cfg["candidates"],
            max_chars=cfg["max_chars"],
            batch_size=cfg["batch_size"],
            search_weight=cfg["search_weight"],
            device=cfg["device"],
            max_length=cfg["max_length"],
            cache_dir=h["hub"],
        )
        c["model_load_local_only"] = True
    except Exception as e:  # noqa: BLE001
        c["model_load_local_only"] = False
        res["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return _finish(res, out)
    res["load_s"] = round(time.perf_counter() - t0, 1)
    m1 = snapshot()
    res["mem_before_load"], res["mem_after_load"] = (
        m0,
        m1,
    )  # rss=현재 작업 집합, peak=시작 뒤 최대(다른 지표). 측정 불가면 None
    res["rss_mb_delta_load"] = (
        round(m1["rss_mb"] - m0["rss_mb"])
        if m0["rss_mb"] is not None and m1["rss_mb"] is not None
        else None
    )
    q, docs = SAMPLE
    scores = [float(x) for x in rr.model.predict([(q, d) for d in docs], show_progress_bar=False)]
    c["score_direction"] = scores[0] == max(scores)
    res["sample_scores"] = [round(x, 3) for x in scores]

    lat = []
    pairs = [(q, docs[i % 3] * 6) for i in range(cfg["candidates"])]
    for _ in range(3):
        t = time.perf_counter()
        rr.model.predict(pairs, batch_size=cfg["batch_size"], show_progress_bar=False)
        lat.append(time.perf_counter() - t)
    res["rerank_20pairs_s"] = [round(x, 2) for x in lat]
    res["cpu_s_total"] = round(time.process_time() - c0, 1)
    res["mem_end"] = snapshot()
    return _finish(res, out)


def _finish(res, out):
    res["pass"] = bool(res["checks"]) and all(res["checks"].values())
    res.setdefault("status", "PASS" if res["pass"] else "FAIL")
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if out:
        Path(out).write_text(txt, encoding="utf-8")
    print(txt)
    print("RERANKER_PREFLIGHT_" + res["status"])
    return {"PASS": 0, "FAIL": 1, "BLOCKED": 2}[res["status"]]


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(
        description="실제 로컬 Cross-Encoder 사전 점검 (종료코드 0 PASS / 1 FAIL / 2 BLOCKED)"
    )
    ap.add_argument("out", nargs="?")
    ap.add_argument(
        "--hf-cache",
        help="hub 폴더 또는 HF_HOME 형태 폴더 (기본: AF_HF_CACHE > HF_HUB_CACHE > HF_HOME/hub > ~/.cache/huggingface/hub)",
    )
    a = ap.parse_args()
    sys.exit(main(a.out, a.hf_cache))
