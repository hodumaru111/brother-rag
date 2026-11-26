"""No-cost / retrieval-only evaluation modes for the web UI. Reuses existing tools; nothing here generates answers.

MODE 1  data quality    : chunk/metadata coverage of the Gold evidence (no API at all)         [light check added here - no equivalent existed]
MODE 2  offline search  : existing `python -m brag.retrieve.tune` with cached query embeddings; every outbound network call is blocked
MODE 3  real search     : same tool, query-embedding API allowed (no answer generation, no LLM); cost shown before running
MODE 4  stored results  : free re-scoring of an existing run (see lab_ui.numeric_rescore) - never presented as a fresh exam
MODE 5  full RAG        : the existing paid engine (wizard step 4)
Not supported: the local cross-encoder is NOT evaluated by `tune` (it only knows hybrid/RRF/minmax/RuleReranker variants); MRR/Recall@K are not
printed by that tool (it reports Hit@k and gold coverage@k).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path

import lab_ui as L

MODES = {
    1: "데이터 품질 검사 (API 0회)",
    2: "오프라인 검색 평가 (외부 호출 0회, 저장된 질문 임베딩 필요)",
    3: "실제 검색 평가 (질문 임베딩 API만 사용, 답변 생성 없음)",
    4: "기존 결과 재평가 (API 0회, 신규 시험 아님)",
    5: "전체 RAG 실전 평가 (유료, 기존 승인·한도 유지)",
}
CORPUS_ID = {
    "MAN-INKJET-CVT830": "inkjet_ko",
    "MAN-LASER-CVL2508": "laser_ko",
    "QSG-INKJET-CVT830": "qsg_inkjet_ko",
    "QSG-LASER-CVL2480": "qsg_laser_ko",
}


def answerable_rows(exam):
    return [r for r in exam["items"] if r["item"]["answerable"]]


def split_counts(exam):
    rows = exam["items"]
    n_ans = len(answerable_rows(exam))
    return {"total": len(rows), "answerable": n_ans, "no_evidence": len(rows) - n_ans}


def export_eval_jsonl(exam, out):
    """Engine exam -> the retrieval tool's EvalItem jsonl (corpus document ids). Answerable and refusal items are both written; the tool scores only answerable ones."""
    lines = []
    for r in exam["items"]:
        it = r["item"]
        d = {
            "qid": it["qid"],
            "question": it["question"],
            "category": it["category"],
            "target_models": it["target_models"],
            "answerable": it["answerable"],
            "gold_answer": it.get("gold_answer"),
            "key_facts": it["key_facts"],
            "gold_evidence": [
                {"document_id": CORPUS_ID[e["document_id"]], "page": e["page"]}
                for e in it["gold_evidence"]
            ],
            "source": it["source"],
            "author": it.get("author"),
        }
        lines.append(json.dumps(d, ensure_ascii=False))
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


# ---------------- MODE 1 ----------------
def chunk_quality(chunks_path, exam):
    """Gold-evidence coverage in the chunk file: page has chunks? target models tagged? table/footnote chunks present? Not a retrieval or answer metric."""
    chunks = [
        json.loads(line)
        for line in Path(chunks_path).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    by_page = {}
    for c in chunks:
        for p in range(c["page_start"], c["page_end"] + 1):
            by_page.setdefault((c["document_id"], p), []).append(c)
    rows, ok = [], 0
    for r in answerable_rows(exam):
        it = r["item"]
        miss_pages, untagged, kinds = [], [], set()
        for e in it["gold_evidence"]:
            cs = by_page.get((CORPUS_ID[e["document_id"]], e["page"]), [])
            if not cs:
                miss_pages.append(f"{e['document_id']} p{e['page']}")
                continue
            kinds |= {c.get("chunk_type") for c in cs}
            tagged = set().union(*[set(c.get("applicable_models") or []) for c in cs])
            untagged += [m for m in it["target_models"] if m not in tagged and tagged]
        good = not miss_pages and not untagged
        ok += good
        rows.append(
            {
                "qid": it["qid"],
                "근거 페이지에 청크 없음": miss_pages,
                "대상 모델 태그 누락": sorted(set(untagged)),
                "청크 유형": sorted(k for k in kinds if k),
            }
        )
    n = len(rows)
    return {
        "mode": 1,
        "metric": "gold 근거 페이지 청크·모델 태그 점검",
        "pass": ok,
        "n": n,
        "rows": rows,
        "not_measured": [
            "검색 성능",
            "답변 정확도",
            "표·각주 내용의 의미 보존(청크 유형 존재 여부만 확인)",
        ],
        "api_calls": {"llm": 0, "embedding": 0},
    }


# ---------------- MODE 2 / 3 ----------------
def query_cache_files(wt):
    return (
        sorted((Path(wt) / "runs" / "cache").glob("query_embeddings_*.json"))
        if (Path(wt) / "runs" / "cache").exists()
        else []
    )


def copy_query_cache(src_repo, wt):
    """Reuse an existing local query-embedding cache (copy only; same file name = same embedding model)."""
    import shutil

    done = []
    for f in query_cache_files(src_repo):
        d = Path(wt) / "runs" / "cache" / f.name
        if not d.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, d)
            done.append(f.name)
    return done


def cache_coverage(wt, exam, embedding_model="text-embedding-3-small"):
    """How many of the exam's answerable questions already have a stored query vector (the tool keys vectors by sha256(question))."""
    import hashlib

    f = Path(wt) / "runs" / "cache" / f"query_embeddings_{embedding_model}.json"
    if not f.exists():
        return 0, len(answerable_rows(exam))
    cache = json.loads(f.read_text(encoding="utf-8"))
    have = sum(
        hashlib.sha256(r["item"]["question"].encode("utf-8")).hexdigest() in cache
        for r in answerable_rows(exam)
    )
    return have, len(answerable_rows(exam))


def parse_table(text):
    rows = []
    for line in text.splitlines():
        if line.startswith("|") and not line.startswith("|---"):
            rows.append([c.strip() for c in line.strip("|").split("|")])
    if len(rows) < 2:
        return []
    head = rows[0]
    return [dict(zip(head, r, strict=False)) for r in rows[1:]]


def tune_env(wt, allow_api, api_key=None):
    """Child-process environment. Offline: no real key and every outbound connection goes to a dead proxy, so a call cannot leave the machine."""
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")}
    env.update(
        PYTHON_DOTENV_DISABLED="1",
        PYTHONUTF8="1",
        PYTHONPATH=str(Path(wt) / "src"),
        HF_HUB_OFFLINE="1",
    )
    if allow_api:
        env["OPENAI_API_KEY"] = api_key or ""
    else:
        dead = "http://127.0.0.1:9"
        env.update(
            OPENAI_API_KEY="offline-no-calls",
            HTTP_PROXY=dead,
            HTTPS_PROXY=dead,
            ALL_PROXY=dead,
            NO_PROXY="",
        )
    return env


def run_tune(
    rag_python, wt, config_rel, eval_jsonl, ks=(5, 8), allow_api=False, api_key=None, timeout=900
):
    """Run the existing retrieval tool. allow_api=False blocks every outbound connection (dead proxy + dummy key) so zero external calls is enforced, not hoped for."""
    env = tune_env(wt, allow_api, api_key)
    cmd = [
        rag_python,
        "-B",
        "-X",
        "utf8",
        "-m",
        "brag.retrieve.tune",
        "--config",
        str(Path(wt) / config_rel),
        "--eval",
        str(eval_jsonl),
        "--k",
        *map(str, ks),
        "--show-misses",
    ]
    r = subprocess.run(
        cmd,
        cwd=str(wt),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    out = r.stdout
    if r.returncode != 0:
        tail = (r.stderr or out)[-600:]
        net = any(w in tail for w in ("Connection", "connect", "APIConnection", "Proxy", "proxy"))
        reason = (
            "질문 임베딩 캐시에 없는 질문이 있어 외부 호출이 필요했지만 차단했습니다(호출 0회). 모드 3(임베딩 API 승인) 또는 캐시 복사를 사용하세요."
            if (net and not allow_api)
            else "검색 도구 실행 실패: " + re.sub(r"sk-[A-Za-z0-9_-]+", "***", tail[-300:])
        )
        return {"ok": False, "reason": reason}
    table = parse_table(out)
    misses = [line for line in out.splitlines() if "miss@" in line]
    return {
        "ok": True,
        "table": table,
        "misses": misses,
        "raw_head": out.splitlines()[0] if out else "",
    }


def save_result(kind, exam_path, payload):
    d = L.WORK / "offline"
    d.mkdir(parents=True, exist_ok=True)
    exam = json.loads(Path(exam_path).read_text(encoding="utf-8"))
    doc = {
        "schema": "offline-eval-1",
        "mode": kind,
        "mode_label": MODES[kind],
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "exam_fingerprint": exam.get("exam_fingerprint"),
        "exam": str(exam_path),
        **payload,
    }
    p = d / f"mode{kind}-{datetime.now():%m%d-%H%M%S}.json"
    p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    return p
