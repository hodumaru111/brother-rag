"""Oracle Context 진단 (개발용 병목 진단 실험 — 운영 코드에 정답·qid·정답 페이지를 넣지 않는다).

    python -m exp_day5.oracle --eval <eval> --run <기존 실행 폴더(O0)> --chunks <청크 jsonl> --qids Q1 Q2 ... \
        --env-file <.env> --out out.json

같은 질문·같은 생성 모델·같은 프롬프트(실행 설정의 prompt_version)로 컨텍스트만 바꿔 `generate_answer` 를 호출한다.
 O0 기존: 실제 검색기가 만든 최종 컨텍스트의 기존 답변(재사용, 신규 호출 없음)
 O1 복구: O0 컨텍스트 + 검색 후보(search_ranked 20·candidates)에는 있었지만 최종에서 탈락한 '필수 근거를 담은' 청크
 O2 Oracle: 필수 근거(key_facts 의 숫자·표현)를 담은 원문 청크 전부 + 값과 쪽이 다른 각주 범례 청크
 O1r O1 과 같은 컨텍스트로 한 번 더 생성(같은 컨텍스트의 생성 변동 측정용 대조군)
 O1t O1 과 같은 청크에 보충 칸(extra_rows)을 운영 구성처럼 질문 관련 줄만 max_chars 로 줄여 넣음(근거 조립 절단의 효과 분리용)
 O3 최소 Oracle: O2 에서 사실마다 가장 잘 맞는 청크 하나와 그 각주 범례만 남김(필수 관계·조건·각주 보존, 나머지 제거)
Oracle 에는 정답 문장이나 gold 답을 넣지 않는다. 청크 본문(원문)만 준다. 근거 청크의 위치는 key_facts(필수 사실 표현)와 gold 쪽으로 찾으며,
이는 '충분한 근거가 주어지면 생성이 맞게 답하는가'를 보는 진단이지 실제 시스템의 동작이 아니다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from .suff_audit import MODEL_CODE, NUM, compact, load_eval, load_records


def load_store(paths: list[Path]) -> dict[str, dict]:
    out = {}
    for p in paths:
        for ln in Path(p).read_text(encoding="utf-8").splitlines():
            if ln.strip():
                c = json.loads(ln)
                out[c["chunk_id"]] = c
    return out


def fact_tokens(fact: str) -> list[str]:
    nums = [t.replace(",", "") for t in NUM.findall(MODEL_CODE.sub(" ", fact))]
    return nums


def fact_score(fact: str, text: str) -> float:
    """청크가 필수 사실을 담은 정도: 숫자 토큰 전부 있으면 1+, 아니면 한글/영문 단어 겹침 비율."""
    body = text.replace(",", "")
    nums = fact_tokens(fact)
    if nums:
        hit = sum(t in body for t in nums) / len(nums)
        return hit + (1.0 if hit == 1.0 else 0.0)
    words = [w for w in re.findall(r"[가-힣A-Za-z][가-힣A-Za-z\-]{1,}", fact)]
    if not words:
        return 0.0
    cb = compact(text)
    return sum(compact(w) in cb for w in words) / len(words)


LEGEND_REF = re.compile(r"각주 정의 (\d+)쪽")


def legend_chunks(store: dict[str, dict], chunk: dict) -> list[str]:
    m = LEGEND_REF.search(chunk["text"])
    if not m:
        return []
    page = int(m.group(1))
    return [
        c["chunk_id"]
        for c in store.values()
        if c["document_id"] == chunk["document_id"]
        and c["chunk_type"] == "footnote"
        and c["page_start"] <= page <= c["page_end"]
    ]


def build_contexts(
    item: dict, trace: dict, store: dict[str, dict], models: list[str]
) -> dict[str, list[str]]:
    facts = item.get("key_facts") or []
    gold_pages = {(g["document_id"], g["page"]) for g in item.get("gold_evidence", [])}
    final = list(dict.fromkeys(trace.get("context", []) + trace.get("extra_rows", [])))
    in_scope = lambda c: (not models) or bool(set(models) & set(c["applicable_models"]))  # noqa: E731
    # O1: 후보에는 있었으나 최종에서 탈락한 필수 근거 청크
    pool = [
        c
        for c in dict.fromkeys(trace.get("search_ranked", []) + trace.get("candidates", []))
        if c not in final and c in store
    ]
    recovered = []
    for f in facts:
        cands = [(fact_score(f, store[c]["text"]), c) for c in pool if in_scope(store[c])]
        cands = [x for x in cands if x[0] >= 1.0]
        if cands:
            recovered.append(max(cands)[1])
    o1 = final + [c for c in dict.fromkeys(recovered) if c not in final]
    # O2/O3: 원문 청크에서 필수 근거 (gold 쪽의 청크 중)
    page_chunks = [
        c
        for c in store.values()
        if (c["document_id"], c["page_start"]) in gold_pages
        and in_scope(c)
        and c["chunk_type"] != "footnote"
    ]
    o2: list[str] = []
    best_per_fact: list[str] = []
    for f in facts:
        scored = sorted(
            ((fact_score(f, c["text"]), c["chunk_id"]) for c in page_chunks), reverse=True
        )
        good = [cid for s, cid in scored if s >= 1.0] or [cid for s, cid in scored[:1] if s > 0]
        o2 += good
        if scored and scored[0][0] > 0:
            best_per_fact.append(scored[0][1])
    leg = []
    for cid in dict.fromkeys(o2):
        leg += legend_chunks(store, store[cid])
    o2 = list(dict.fromkeys(o2 + leg))
    leg3 = []
    for cid in dict.fromkeys(best_per_fact):
        leg3 += legend_chunks(store, store[cid])
    o3 = list(dict.fromkeys(best_per_fact + leg3))
    return {"O1": o1, "O2": o2, "O3": o3}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, action="append", required=True)
    ap.add_argument("--qids", nargs="+", required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--arms", default="O1,O2,O3")
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    import yaml

    from brag.generate.generator import generate_answer
    from brag.generate.llm import LLMClient
    from brag.generate.select import select_lines, simple_tokenize
    from brag.models import in_scope_codes
    from brag.runtime import Deadline
    from brag.schemas import Chunk

    from .llm_grade import Grader

    items = load_eval(a.eval)
    recs = load_records(a.run)
    cfg = yaml.safe_load((a.run / "config.yaml").read_text(encoding="utf-8"))
    client = LLMClient(cfg)
    pv = cfg["generation"]["prompt_version"]
    trace = {}
    for ln in (a.run / "trace.jsonl").read_text(encoding="utf-8").splitlines():
        if ln.strip():
            t = json.loads(ln)
            trace[t["qid"]] = t
    store = load_store(a.chunks)
    grader = Grader("configs/base.yaml", Path(".cache/suff/grade_cache.jsonl"))
    arms = a.arms.split(",")
    res = json.loads(a.out.read_text(encoding="utf-8")) if a.out.exists() else {}
    tot = {"in": 0, "out": 0, "cost": 0.0}
    for qid in a.qids:
        it = items[qid]
        models = in_scope_codes(it["question"])
        ctxs = build_contexts(it, trace.get(qid, {}), store, models)
        row = res.get(qid, {})
        row["O0"] = {
            "answer": recs[qid].get("answer", ""),
            "status": recs[qid]["status"],
            "citations": recs[qid].get("citations", []),
            "n_chunks": len(trace.get(qid, {}).get("context", []))
            + len(trace.get(qid, {}).get("extra_rows", [])),
        }
        for arm in arms:
            if arm in row and "answer" in row[arm]:
                continue
            ids = ctxs["O1" if arm in ("O1r", "O1t") else arm]
            if not ids:
                row[arm] = {"skipped": "no chunks"}
                continue
            base_arm = "O1" if arm in ("O1r", "O1t") else arm
            ids = ctxs[base_arm]
            rows = []
            for c in ids:
                d = {k: v for k, v in store[c].items() if k in Chunk.model_fields}
                if (
                    arm == "O1t"
                    and c in set(trace.get(qid, {}).get("extra_rows", []))
                    and store[c]["chunk_type"] == "table_row"
                ):
                    d["text"] = select_lines(
                        d["text"],
                        [it["question"]],
                        simple_tokenize,
                        max_chars=int(cfg["optimization"]["extra_rows"]["max_chars"]),
                        head_lines=1,
                    )
                rows.append(d)
            chunks = [Chunk(**d) for d in rows]
            gen = generate_answer(it["question"], chunks, models, Deadline(90), client, pv)
            tin = sum(c.input_tokens for c in gen.llm_calls)
            tout = sum(c.output_tokens for c in gen.llm_calls)
            tot["in"] += tin
            tot["out"] += tout
            tot["cost"] += sum(c.cost_usd for c in gen.llm_calls)
            row[arm] = {
                "answer": gen.answer,
                "status": gen.status.value,
                "citations": gen.citations,
                "n_chunks": len(ids),
                "chunk_ids": ids,
                "in_tok": tin,
                "out_tok": tout,
            }
        res[qid] = row
        # 의미 채점
        for arm in ["O0", *arms]:
            r = row.get(arm)
            if not r or "status" not in r:
                continue
            fake = {"status": r["status"], "answer": r.get("answer", "")}
            r["answer_score"] = grader.grade_run({qid: it}, {qid: fake})[qid]
        print(
            qid,
            {
                k: (row[k].get("answer_score"), row[k].get("n_chunks"))
                for k in ["O0", *arms]
                if k in row and isinstance(row[k], dict)
            },
            flush=True,
        )
        a.out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        f"생성 토큰 입력 {tot['in']} 출력 {tot['out']} 비용 ${tot['cost']:.4f}; 채점 비용 ${grader.cost:.4f}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
