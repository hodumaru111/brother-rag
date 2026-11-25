"""실제 B2 RagPipeline(검색~doc_coverage~컨텍스트 선택)을 캐시 replay + 가짜 LLM 으로 오프라인 실행해 문항별 상태를 캡처한다 (API 0회).
 - 질문 분해: Phase 2 rewrite_cache replay (두 후보가 같은 하위 검색어), 질의 임베딩: query_embeddings replay.
 - 캡처: 질문, 모델, 파이프라인이 고른 컨텍스트(chunk_id 순서), 병합된 검색 후보(최대 20 + doc_coverage 보강), 검색 순위(search_ranked).
 - 이후 조립 기술(AF-08~13)은 이 캡처 위에서 순수 함수로 평가한다(검색은 한 번만 실행).
사용: python -m af_ultimate.capture --arm AF-07d --out <dir>"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(WORK / "tools"))


def sha(t):
    return hashlib.sha256(t.encode("utf-8")).hexdigest()


def load_items():
    """검색 진단용 185문항(기존 BM25 평가와 같은 정의)."""
    src = (
        open(WORK / "tools/bm25_compare.py", encoding="utf-8")
        .read()
        .split("KS = (1, 3, 5, 8)")[0]
        .replace('sys.stdout.reconfigure(encoding="utf-8")', "pass")
        .replace("print({s: sum", "(lambda *a: None)({s: sum")
    )
    ns = {"__name__": "x", "__file__": str(WORK / "tools/bm25_compare.py")}
    exec(src, ns)
    return ns["items"], ns["SETKIND"]


def build(arm="AF-07d", live_cfg=None):
    import af_generation_eval as AF

    from brag.config import load_config
    from brag.generate.llm import FakeBackend, LLMClient
    from brag.pipeline import RagPipeline, build_retriever

    cfg_path = live_cfg or next((WORK / "af_generation").glob(f"live-*/live_{arm}.yaml"))
    cfg = load_config(cfg_path)
    store = AF.validate_arm(arm)
    llm = LLMClient(cfg, backend=FakeBackend(lambda u: "mock 답변 [1]."))
    pipe = RagPipeline(cfg, store=store, llm=llm)
    pipe.retriever = build_retriever(cfg)
    return pipe, cfg, store


def install_replay(lenient=False):
    import openai.resources.embeddings as E

    import brag.generate.llm_steps as LS

    # 캐시 파일(비공개·승인 대상)이 없으면 lenient(mock) 모드에서만 빈 캐시로 진행(가짜 임베딩/분해 없음). 엄격 모드는 파일이 반드시 필요
    def _load(name):
        f = WORK / "hybrid" / name
        if not f.is_file() and lenient:
            return {}
        return json.loads(f.read_text(encoding="utf-8"))

    qe = _load("query_embeddings.json")
    rw = _load("rewrite_cache.json")
    miss = []

    def emb(self, *a, **kw):
        t = kw["input"]
        if not isinstance(t, str) or sha(t) not in qe:
            miss.append(str(t)[:40])
            if not lenient:
                raise KeyError("질의 임베딩 캐시 없음(API 호출 금지)")
            import random

            r = random.Random(sha(str(t)))
            return SimpleNamespace(
                data=[SimpleNamespace(embedding=[r.uniform(-1, 1) for _ in range(1536)], index=0)],
                usage=SimpleNamespace(total_tokens=0, prompt_tokens=0),
            )
        return SimpleNamespace(
            data=[SimpleNamespace(embedding=qe[sha(t)], index=0)],
            usage=SimpleNamespace(total_tokens=0, prompt_tokens=0),
        )

    def dec(question, client, deadline, *, prompt, max_queries):
        e = rw.get(question)
        if e is None:
            miss.append(question[:40])
            if not lenient:
                raise KeyError("질문 분해 캐시 없음(API 호출 금지)")
            return [question], [], 0
        return list(e["queries"]), [], e.get("dropped", 0)

    E.Embeddings.create = emb
    LS.decompose = dec
    import openai.resources.chat.completions as C

    def nochat(self, *a, **kw):
        raise RuntimeError("API 호출 차단")

    C.Completions.create = nochat
    return miss


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", default="AF-07d")
    ap.add_argument("--out", required=True)
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    os.environ.setdefault(
        "OPENAI_API_KEY", "offline-dummy-credential"
    )  # 클라이언트 생성용 더미(호출은 모두 차단됨)
    from brag.runtime import Deadline
    from brag.schemas import Stage

    miss = install_replay()
    pipe, cfg, store = build(a.arm)
    items, kind = load_items()
    if a.limit:
        items = items[: a.limit]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = []
    t0 = time.time()
    for n, it in enumerate(items, 1):
        tr = {}
        res = pipe.answer(it["question"], Deadline(600), tr)
        final = res.retrieval.get(Stage.RERANK) or []
        rows.append(
            {
                "set": it["set"],
                "qid": it["qid"],
                "kind": kind[it["set"]],
                "question": it["question"],
                "groups": it["groups"],
                "models": list(res.detected_models or []),
                "status": str(getattr(res.status, "value", res.status)),
                "context": tr.get("context", []),
                "coverage_added": tr.get("coverage_added", []),
                "ranked": [h.chunk_id for h in sorted(final, key=lambda h: h.rank)],
                "search_ranked": tr.get("search_ranked", []),
                "subqueries": res.rewritten_query,
            }
        )
        if n % 20 == 0:
            print(n, round(time.time() - t0), "s", flush=True)
    json.dump(
        {
            "arm": a.arm,
            "n": len(rows),
            "missing_cache": miss,
            "cfg": str(Path(cfg["name"])),
            "rows": rows,
        },
        open(out / f"capture_{a.arm}.json", "w", encoding="utf-8"),
        ensure_ascii=False,
    )
    print("done", len(rows), "missing", len(miss))


def fake_chat_impl():
    """mock 전용 가짜 chat: 분해 요청은 NONE, 생성은 인용 포함 한 줄. 토큰은 글자 수 근사(token_source=estimated 와 동일하게 취급)."""

    def f(self, *a, **kw):
        text = "".join(m.get("content") or "" for m in kw.get("messages") or [])
        out = (
            "NONE"
            if ("검색어" in text and "[질문]" in text and "[근거]" not in text)
            else "mock 답변입니다 [1]."
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=out))],
            usage=SimpleNamespace(
                prompt_tokens=max(1, int(len(text) * 0.72)),
                completion_tokens=max(1, int(len(out) * 0.72)),
            ),
            model="mock-model",
        )

    return f


if __name__ == "__main__":
    main()
