"""실제 로컬 Cross-Encoder 사전 점검(API 0·신규 다운로드 0). 하나라도 실패하면 종료코드 1 — 하이브리드로 대체하지 않는다.
사용: python -m af_ultimate.rr_preflight [출력 json]
점검: torch·sentence-transformers 로드, 로컬 모델 캐시(local_files_only), 점수 방향 sanity, #122 k5_mx 설정과 값 일치, 지연·메모리·CPU 기록."""

import json
import os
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


def rss_mb():
    try:
        import ctypes
        from ctypes import wintypes

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("pf", wintypes.DWORD)] + [
                (n, ctypes.c_size_t)
                for n in ("peak", "ws", "a", "b", "c", "d", "pagefile", "peakpagefile")
            ]

        pmc = PMC()
        pmc.cb = ctypes.sizeof(pmc)
        ctypes.windll.psapi.GetProcessMemoryInfo(
            ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb
        )
        return pmc.ws / 2**20
    except Exception:  # noqa: BLE001 - 비 Windows
        import resource

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def main(out=None):
    from af_ultimate.live import LOCAL_RERANK_K5MX

    res = {"checks": {}, "config": LOCAL_RERANK_K5MX}
    c = res["checks"]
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
    r0, t0, c0 = rss_mb(), time.perf_counter(), time.process_time()
    try:
        rr = CrossEncoderReranker(
            model=cfg["model"],
            candidate_k=cfg["candidates"],
            max_chars=cfg["max_chars"],
            batch_size=cfg["batch_size"],
            search_weight=cfg["search_weight"],
            device=cfg["device"],
            max_length=cfg["max_length"],
            cache_dir=os.environ.get("HF_HOME") or None,
        )
        c["model_load_local_only"] = True
    except Exception as e:  # noqa: BLE001
        c["model_load_local_only"] = False
        res["error"] = f"{type(e).__name__}: {str(e)[:300]}"
        return _finish(res, out)
    res["load_s"] = round(time.perf_counter() - t0, 1)
    res["rss_mb_after_load"] = round(rss_mb())
    res["rss_mb_delta_load"] = round(rss_mb() - r0)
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
    res["rss_mb_peak"] = round(rss_mb())
    return _finish(res, out)


def _finish(res, out):
    res["pass"] = bool(res["checks"]) and all(res["checks"].values())
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if out:
        Path(out).write_text(txt, encoding="utf-8")
    print(txt)
    print("RERANKER_PREFLIGHT_" + ("PASS" if res["pass"] else "FAIL"))
    return 0 if res["pass"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else None))
