"""압축 컨텍스트 의미 보존 검증(소량 실제 API: 의미 판정 호출만, 생성 호출 0).

    python -m exp_day5.semantic_preserve --eval <eval.jsonl> --run <selector 를 켠 run 폴더> --chunks <D1 청크> --env-file <.env> [--out result.json]

Dynamic Top-K 가 실제로 컨텍스트를 줄인 문항(trace.selector.dynamic_k.trimmed 비어 있지 않음)마다,
 · 압축 전 = 최종 컨텍스트 + 뺀 청크, 압축 후 = 최종 컨텍스트
각각에 대해 필수 사실(key_facts)이 '그 근거 문서만으로' 뒷받침되는지를 LLM 이 사실별 1/0.5/0 으로 판정한다(정답 답변이 아니라 근거 충분성).
압축 전에는 뒷받침되던 사실이 압축 후 뒷받침이 줄면 의미 손실로 센다. 숫자·어휘 보존 검사(g1)가 잡지 못하는 의미 손실을 보는 보완 점검이다.
판정 모델은 생성과 같은 모델(자기 판정 편향 가능)이고 결과는 내부 점검이며 공식 점수가 아니다. 같은 (질문, 근거, Gold) 판정은 캐시를 재사용한다.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from brag.generate.store import ChunkStore

from .g1_check import _ctx_ids, error_qids, load_trace
from .suff_audit import load_eval, load_records

PROMPT = """당신은 엄격한 검수자입니다. 아래 [근거 문서]만 보고, [질문]에 답하기 위한 [필수 사실] 각각이 근거 문서만으로 뒷받침되는지 평가하세요.
- 1: 근거 문서에 그 사실(수치·단위·모델·조건 포함)이 분명히 있다.
- 0.5: 일부만 있다(조건·모델 구분·단위 중 일부가 근거에 없거나 모호하다).
- 0: 근거 문서만으로는 확인할 수 없다.
다른 문서·상식으로 보충하지 마세요. 필수 사실에 없는 정보는 평가하지 않습니다.

[질문]
{question}

[필수 사실]
{facts}

[근거 문서]
{context}

JSON 한 줄로만 답하세요: {{"scores":[필수 사실 순서대로 1 또는 0.5 또는 0], "note":"한 문장"}}"""


def _key(question: str, facts: list[str], context: str) -> str:
    raw = json.dumps([question, facts, context], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def judge(client, cache: dict, cache_path: Path, question: str, facts: list[str], context: str):
    from brag.runtime import Deadline

    key = _key(question, facts, context)
    if key in cache:
        return cache[key]
    prompt = PROMPT.format(
        question=question,
        facts="\n".join(f"{i + 1}. {f}" for i, f in enumerate(facts)),
        context=context,
    )
    text, calls = client.complete(prompt, Deadline(120), purpose="other")
    m = re.search(r"\{.*\}", text, re.S)
    scores = None
    note = ""
    if m:
        try:
            d = json.loads(m.group(0))
            scores = [float(x) for x in d["scores"]]
            note = str(d.get("note", ""))[:200]
        except Exception:  # noqa: BLE001
            scores = None
    if not scores or len(scores) != len(facts):
        scores, note = [0.0] * len(facts), "PARSE_FAIL " + text[:80]
    rec = {
        "key": key,
        "scores": scores,
        "note": note,
        "cost": sum(c.cost_usd for c in calls),
    }
    cache[key] = rec
    with cache_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def render_context(store: ChunkStore, ids: list[str]) -> str:
    parts = []
    for n, cid in enumerate(ids, 1):
        c = store.get(cid)
        if c is not None:
            parts.append(f"[{n}] (적용 모델: {', '.join(c.applicable_models)}) {c.text}")
    return "\n\n".join(parts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval", type=Path, required=True)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--chunks", type=Path, required=True)
    ap.add_argument("--env-file", type=Path)
    ap.add_argument("--cache", type=Path, default=Path(".cache/safe/semantic_cache.jsonl"))
    ap.add_argument("--out", type=Path)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    if a.env_file:
        from dotenv import load_dotenv

        load_dotenv(a.env_file, override=False)
    items, store = load_eval(a.eval), ChunkStore.from_jsonl(a.chunks)
    recs, trace = load_records(a.run), load_trace(a.run)
    skip = error_qids(recs)
    targets = []
    for qid, it in items.items():
        t = trace.get(qid)
        trimmed = ((t or {}).get("selector") or {}).get("dynamic_k", {}).get("trimmed") or []
        if (
            t is None
            or qid in skip
            or not trimmed
            or not it.get("key_facts")
            or not it["answerable"]
        ):
            continue
        after = _ctx_ids(t)
        before = after + [c for c in trimmed if c not in after]
        targets.append((qid, it, before, after, trimmed))
    print(f"압축이 일어난 문항 {len(targets)}개 (판정 호출 {2 * len(targets)}회 이하)")
    if a.dry_run or not targets:
        return 0
    from brag.config import load_config
    from brag.generate.llm import LLMClient

    cfg = load_config("configs/base.yaml")
    cfg["generation"]["reasoning_effort"] = "low"
    cfg["generation"]["max_output_tokens"] = 700
    cfg["generation"]["reasoning_effort_by_purpose"] = {}
    client = LLMClient(cfg)
    a.cache.parent.mkdir(parents=True, exist_ok=True)
    cache: dict = {}
    if a.cache.exists():
        for ln in a.cache.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                r = json.loads(ln)
                cache[r["key"]] = r
    rows = []
    for qid, it, before, after, trimmed in targets:
        facts = it["key_facts"]
        rb = judge(client, cache, a.cache, it["question"], facts, render_context(store, before))
        ra = judge(client, cache, a.cache, it["question"], facts, render_context(store, after))
        lost = [f for f, x, y in zip(facts, rb["scores"], ra["scores"], strict=True) if y < x]
        gained = [f for f, x, y in zip(facts, rb["scores"], ra["scores"], strict=True) if y > x]
        chars_b = sum(len(store.get(c).text) for c in before if store.get(c))
        chars_a = sum(len(store.get(c).text) for c in after if store.get(c))
        rows.append(
            {
                "qid": qid,
                "trimmed": len(trimmed),
                "chars_before": chars_b,
                "chars_after": chars_a,
                "before": rb["scores"],
                "after": ra["scores"],
                "lost_facts": lost,
                "gained_facts": gained,
                "note_after": ra["note"],
            }
        )
        flag = "손실" if lost else "유지"
        print(
            f"{qid}: 청크 −{len(trimmed)} 글자 {chars_b}→{chars_a} ({chars_a / max(chars_b, 1) - 1:+.0%}) "
            f"전 {sum(rb['scores']) / len(facts):.2f} 후 {sum(ra['scores']) / len(facts):.2f} → {flag}"
        )
    lost_q = [r["qid"] for r in rows if r["lost_facts"]]
    print(
        f"요약: 문항 {len(rows)} 중 의미 손실 {len(lost_q)} {lost_q}, "
        f"글자 {sum(r['chars_before'] for r in rows)}→{sum(r['chars_after'] for r in rows)}"
    )
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(
            json.dumps({"rows": rows, "lost_questions": lost_q}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
