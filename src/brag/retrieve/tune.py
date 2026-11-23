"""[역할 B] 검색 단계만 빠르게 비교하는 오프라인 도구 (생성·LLM 호출 없음).

    python -m brag.retrieve.tune --config configs/experiments/B_hybrid.yaml --eval eval/dev_team.jsonl

- 질문 임베딩은 runs/cache/ 에 한 번만 저장하고 재사용한다 (처음 실행 때만 임베딩 API 호출).
- 파이프라인과 같은 방식으로 질문에서 모델을 뽑아 모델 필터를 적용한다.
- 지표: 정답형 문항 기준 Hit@k(metrics.is_hit 와 같은 판정)와 gold coverage@k
  (정답 근거 페이지 중 상위 k 안에 든 비율, 여러 근거가 필요한 문항 확인용).
- 결과는 화면에만 출력한다. 질문 원문·청크 본문은 출력하지 않는다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Callable
from itertools import zip_longest
from pathlib import Path

from brag.config import load_config
from brag.evaluate.metrics import is_hit
from brag.io import read_jsonl
from brag.models import in_scope_codes
from brag.retrieve.base import rrf
from brag.retrieve.bm25 import BM25Retriever
from brag.retrieve.build_index import load_chunks
from brag.retrieve.hybrid import HybridRetriever, hybrid_settings, minmax_fusion
from brag.retrieve.rerank import RuleReranker
from brag.retrieve.vector import build_retriever as build_vector_retriever
from brag.schemas import EvalItem, RetrievalHit

CACHE_DIR = Path("runs/cache")


def coverage(hits: list[RetrievalHit], item: EvalItem, k: int) -> float:
    """정답 근거 페이지 중 상위 k 안에 든 비율."""
    top = sorted(hits, key=lambda h: h.rank)[:k]
    found = sum(
        1
        for g in item.gold_evidence
        if any(h.document_id == g.document_id and h.page_start <= g.page <= h.page_end for h in top)
    )
    return found / len(item.gold_evidence) if item.gold_evidence else 0.0


def weighted_rrf(
    rankings: list[list[RetrievalHit]], weights: list[float], k: int, top_k: int
) -> list[RetrievalHit]:
    """가중치 RRF. 가중치가 모두 1이면 base.rrf 와 같다."""
    score: dict[str, float] = {}
    first: dict[str, RetrievalHit] = {}
    for hits, w in zip(rankings, weights, strict=True):
        for h in hits:
            score[h.chunk_id] = score.get(h.chunk_id, 0.0) + w / (k + h.rank)
            first.setdefault(h.chunk_id, h)
    ordered = sorted(score, key=lambda c: score[c], reverse=True)[:top_k]
    return [
        first[c].model_copy(update={"rank": i, "score": round(score[c], 6)})
        for i, c in enumerate(ordered, 1)
    ]


def interleave(
    first: list[RetrievalHit], second: list[RetrievalHit], top_k: int
) -> list[RetrievalHit]:
    """두 결과를 한 개씩 번갈아 넣는다 (first 먼저). chunk_id 중복은 건너뛴다.

    한쪽이 먼저 끝나면 다른 쪽의 남은 후보를 이어서 넣는다 (#58 리뷰).
    """
    out: list[RetrievalHit] = []
    seen: set[str] = set()
    for pair in zip_longest(first, second):
        for h in pair:
            if h is not None and h.chunk_id not in seen and len(out) < top_k:
                seen.add(h.chunk_id)
                out.append(h.model_copy(update={"rank": len(out) + 1}))
    return out


def load_items(paths: list[Path]) -> list[EvalItem]:
    """평가 파일들을 읽는다. 같은 qid 가 두 번 나오면 검색·임베딩 전에 멈춘다 (#58 리뷰).

    qid 로 결과를 모으므로, 중복을 두면 뒤 문항이 앞 문항 결과를 덮어써 집계가 틀린다.
    """
    items: list[EvalItem] = []
    where: dict[str, Path] = {}
    dups: list[str] = []
    for path in paths:
        for row in read_jsonl(path):
            it = EvalItem.model_validate(row)
            if it.qid in where:
                dups.append(f"{it.qid} ({where[it.qid]} / {path})")
            else:
                where[it.qid] = path
            items.append(it)
    if dups:
        raise SystemExit("같은 qid 가 여러 번 있어 중단합니다: " + ", ".join(dups))
    return items


Variant = Callable[[str, list[RetrievalHit], list[RetrievalHit]], list[RetrievalHit]]


def service_variant(rcfg: dict, *, bm25: BM25Retriever | None = None) -> tuple[str, Variant, int]:
    """설정 파일이 실제 서비스에서 내는 최종 후보와 같은 계산 (#58 리뷰).

    파이프라인은 마지막 단계의 top_k 로 검색기를 부르고, HybridRetriever 는 설정의
    vector/bm25 top_k 로 후보를 받아 같은 fuse 로 합친다. 반환: (표 이름, 함수, 필요한 후보 수).
    """
    stage = rcfg["stages"][-1]
    top = int(rcfg[stage]["top_n"] if stage == "rerank" else rcfg[stage]["top_k"])
    if stage == "vector":
        return f"vector top {top}", lambda _q, v, b: v[:top], top
    if stage == "bm25":
        return f"bm25 top {top}", lambda _q, v, b: b[:top], top
    if stage not in {"hybrid", "rerank"}:
        raise SystemExit(f"tune 은 vector·bm25·hybrid·rerank 단계만 지원합니다: {stage}")
    s = hybrid_settings(rcfg)
    fusion = HybridRetriever(None, bm25, **s)
    detail = f"k={s['rrf_k']}" if s["method"] == "rrf" else f"bm25 {s['weights'][1]}"
    name = f"{s['method']} v{s['vector_k']}+b{s['bm25_k']}, {detail}, top {top}"
    need = max(s["vector_k"], s["bm25_k"])
    if stage == "hybrid":
        return name, lambda _q, v, b: fusion.fuse(v[: s["vector_k"]], b[: s["bm25_k"]], top), need

    if bm25 is None:
        raise ValueError("rerank 실서비스 비교에는 BM25Retriever가 필요합니다")
    settings = rcfg["rerank"]
    candidate_k = max(top, int(settings["candidate_k"]))
    reranker = RuleReranker(
        fusion,
        bm25.chunks,
        candidate_k=candidate_k,
        phrase_bonus=float(settings["phrase_bonus"]),
        section_bonus=float(settings.get("section_bonus", 0.0)),
        quantity_bonus=float(settings.get("quantity_bonus", 0.0)),
    )
    return (
        f"{name}, rule rerank {candidate_k}→{top}",
        lambda q, v, b: reranker.rerank(
            q, fusion.fuse(v[: s["vector_k"]], b[: s["bm25_k"]], candidate_k), top
        ),
        need,
    )


def cached_embedder(
    model: str, embed: Callable[[str], list[float]]
) -> Callable[[str], list[float]]:
    """질문 임베딩을 runs/cache 에 저장해 두고 재사용한다."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"query_embeddings_{model}.json"
    cache: dict[str, list[float]] = (
        json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    )

    def get(query: str) -> list[float]:
        key = hashlib.sha256(query.encode("utf-8")).hexdigest()
        if key not in cache:
            cache[key] = embed(query)
            path.write_text(json.dumps(cache), encoding="utf-8")
        return cache[key]

    return get


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--config", type=Path, default=Path("configs/experiments/B_hybrid.yaml"))
    p.add_argument("--eval", type=Path, nargs="+", default=[Path("eval/dev_team.jsonl")])
    p.add_argument("--k", type=int, nargs="+", default=[5], help="예: --k 5 8 10")
    p.add_argument("--show-misses", action="store_true", help="구성별 Miss 문항 qid 출력")
    a = p.parse_args()

    cfg = load_config(a.config)
    rcfg = cfg["retrieval"]
    model_filter = bool(rcfg.get("model_filter", True))
    items = load_items(a.eval)
    answerable = [it for it in items if it.answerable]
    vector = build_vector_retriever(cfg)
    vector.embed_query = cached_embedder(rcfg["vector"]["embedding_model"], vector.embed_query)
    # 서비스(hybrid.build_retriever)와 같은 BM25 설정으로 만든다 (#62 리뷰: YAML 만 바꿔 켬/끔 비교 가능)
    bm25 = BM25Retriever(
        load_chunks(Path(cfg["data"]["chunks"])),
        kiwi_multi_dict=bool(rcfg["bm25"].get("kiwi_multi_dict", True)),
    )
    service_name, service_fn, service_need = service_variant(rcfg, bm25=bm25)

    # 각 검색기 후보를 넉넉히 받아 두고 구성별로 잘라 쓴다 (설정 top_k 가 더 크면 그만큼)
    pool = max(100, service_need)
    runs: dict[str, tuple[list[RetrievalHit], list[RetrievalHit]]] = {}
    for it in answerable:
        models = in_scope_codes(it.question) if model_filter else []
        runs[it.qid] = (
            vector.search(it.question, models, pool),
            bm25.search(it.question, models, pool),
        )

    rrf_k = int(rcfg["hybrid"]["rrf_k"])
    variants: dict[str, Variant] = {
        # 설정값과 서비스 결합 코드 그대로 (아래 고정 비교 행과 구분)
        f"실서비스 {a.config.stem} ({service_name})": service_fn,
        "vector": lambda _q, v, b: v,
        "bm25": lambda _q, v, b: b,
        f"rrf v20+b20, k={rrf_k} (고정 비교)": lambda _q, v, b: rrf(
            [v[:20], b[:20]], k=rrf_k, top_k=20
        ),
    }
    for n in (10, 50):
        variants[f"rrf v{n}+b{n}, k={rrf_k}"] = lambda _q, v, b, n=n: rrf(
            [v[:n], b[:n]], k=rrf_k, top_k=20
        )
    for rk in (10, 30):
        variants[f"rrf v20+b20, k={rk}"] = lambda _q, v, b, rk=rk: rrf(
            [v[:20], b[:20]], k=rk, top_k=20
        )
    for w in (1.5, 2.0, 3.0):
        variants[f"wrrf bm25x{w}, k={rrf_k}"] = lambda _q, v, b, w=w: weighted_rrf(
            [v[:20], b[:20]], [1.0, w], k=rrf_k, top_k=20
        )
    variants["interleave bm25 먼저"] = lambda _q, v, b: interleave(b[:20], v[:20], 20)
    variants["interleave vector 먼저"] = lambda _q, v, b: interleave(v[:20], b[:20], 20)
    for n in (20, 50):
        for w in (0.5, 0.7):
            variants[f"minmax v{n}+b{n}, bm25 {w}"] = lambda _q, v, b, w=w, n=n: minmax_fusion(
                [v[:n], b[:n]], [round(1 - w, 1), w], top_k=20
            )

    ks = sorted({1, 3, *a.k})
    n = len(answerable)
    print(f"정답형 {n}문항, model_filter={model_filter} (coverage 는 가장 큰 k 기준)")
    print("| 구성 | " + " | ".join(f"Hit@{k}" for k in ks) + f" | coverage@{ks[-1]} |")
    print("|---|" + "---:|" * (len(ks) + 1))
    for name, fn in variants.items():
        results = {it.qid: fn(it.question, *runs[it.qid]) for it in answerable}
        cells = [f"{sum(is_hit(results[it.qid], it, k) for it in answerable)}/{n}" for k in ks]
        cov = sum(coverage(results[it.qid], it, ks[-1]) for it in answerable) / n
        print(f"| {name} | " + " | ".join(cells) + f" | {cov:.3f} |")
        if a.show_misses:
            miss = [it.qid for it in answerable if not is_hit(results[it.qid], it, ks[-1])]
            print(f"|  ↳ miss@{ks[-1]} | {', '.join(miss)} |")


if __name__ == "__main__":
    main()
