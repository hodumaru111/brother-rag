"""G1 로컬 검증(API 0): 저장된 실행 기록·trace·청크·사실 저장소만으로 후보를 기준선과 비교한다.

    python -m exp_day5.handoff_eval g1 --set max30 --run <후보 run 폴더> [--base-run <기준선 run 폴더>] [--chunks ..] [--facts ..]

점검 항목(각 PASS / FAIL / 미검증 / 정보):
 1 필수 근거 확보율      숫자가 있는 필수 사실(key_facts)이 최종 컨텍스트에 있는 비율(후보 ≥ 기준선이어야 PASS)
 2 사실 행 탈락          기준선 컨텍스트의 table_row 청크가 후보에서 빠진 수(0 이어야 PASS)
 3 압축 정보 손실        기준선 컨텍스트에는 있던 필수 사실이 후보에서 사라진 수(0 이어야 PASS)
 4 결정론 추론 적용률    적용·fallback 사유(trace 가 있으면 그 기록, 없으면 평가셋 질문으로 오프라인 계산)
 5 질문·속성 매칭        엔진이 속성 차원 불일치로 버린 항목·일부만 판단 가능해 fallback 한 수(정보), 적용 계획에 불일치 항목이 남았으면 FAIL
 6 API 인용 변환 불변식  convert.to_response 통과 후 근거 ⊆ retrieved, 근거 ≤ 5, retrieved ≤ 20(위반 0 이어야 PASS)
 7 토큰                  기록에 llm_calls 가 있으면 실측(기존 실행 재사용), 없으면 컨텍스트 글자 수로 추정(추정은 실제 API 성능 개선이 아님)
 9 근거 있는 사실 부정   결정론 판단에서 '확인됨' 인 요구를 답변이 값 없이 '없다·확인되지 않는다' 로 부정한 문장 수(0 이어야 PASS, 문자열 휴리스틱)
 8 검색 회귀             trace.search_ranked 의 정답 쪽 Hit@5·Hit@20(Hit@k 단독으로 탈락시키지 않는다 — 정보)
기록이 없는 항목은 통과로 보지 않고 '미검증' 으로 표시한다. 글자 수·추정 토큰 개선은 실제 생성 성능 개선이 아니다.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

from .suff_audit import load_eval, load_records
from .suff_funnel import numeric_tokens


def load_trace(run: Path) -> dict[str, dict]:
    sub = (
        run
        if (run / "trace.jsonl").exists()
        else next((p for p in run.iterdir() if p.is_dir()), run)
    )
    tf = sub / "trace.jsonl"
    if not tf.exists():
        return {}
    return {
        json.loads(x)["qid"]: json.loads(x)
        for x in tf.read_text(encoding="utf-8").splitlines()
        if x.strip()
    }


def _ctx_ids(t: dict) -> list[str]:
    return list(dict.fromkeys((t.get("context") or []) + (t.get("extra_rows") or [])))


def _texts(store, ids):
    return [store.get(i).text for i in ids if store.get(i) is not None]


ERR_STATUS = {"timeout", "retrieval_error", "generation_error"}


def error_qids(recs) -> set[str]:
    """실행 오류(시간 초과·검색/생성 오류) 문항 — 컨텍스트가 만들어지지 않아 근거 비교에서 제외하고 따로 보고한다."""
    return {q for q, r in recs.items() if r.get("status") in ERR_STATUS}


def required_fact_rate(items, trace, store, skip=frozenset()):
    """숫자가 있는 필수 사실 중 컨텍스트에 있는 비율과 (qid, 사실) 집합. skip 문항은 제외."""
    have, total = set(), 0
    for qid, it in items.items():
        t = trace.get(qid)
        if t is None or qid in skip or "context" not in t or not it["answerable"]:
            continue
        body = " ".join(_texts(store, _ctx_ids(t))).replace(",", "")
        for f in it.get("key_facts") or []:
            toks = numeric_tokens(f)
            if not toks:
                continue
            total += 1
            if all(x in body for x in toks):
                have.add((qid, f))
    return (len(have) / total if total else None), have, total


_WORD = re.compile(r"[0-9A-Za-z가-힣./%]{2,}")


def lexical_retention(fact: str, body_words: set[str]) -> float:
    """필수 사실(숫자 없는 서술형 포함)의 어휘가 컨텍스트에 남아 있는 비율. 의미 판정이 아니라 어휘 손실 경보용."""
    w = set(_WORD.findall(fact))
    return len(w & body_words) / len(w) if w else 1.0


def lexical_losses(items, trace_base, trace_cand, store, skip=frozenset()):
    """기준선 컨텍스트에는 어휘가 충분히(≥0.8) 있던 필수 사실이 후보에서 크게(<0.6) 줄어든 (qid, 사실) 목록."""
    out = []
    for qid, it in items.items():
        tb, tc = trace_base.get(qid), trace_cand.get(qid)
        if (
            not it["answerable"]
            or qid in skip
            or not tb
            or not tc
            or "context" not in tb
            or "context" not in tc
        ):
            continue
        wb = set(_WORD.findall(" ".join(_texts(store, _ctx_ids(tb)))))
        wc = set(_WORD.findall(" ".join(_texts(store, _ctx_ids(tc)))))
        for f in it.get("key_facts") or []:
            if lexical_retention(f, wb) >= 0.8 and lexical_retention(f, wc) < 0.6:
                out.append((qid, f))
    return out


def search_hits(items, trace):
    h5 = h20 = n = 0
    for qid, it in items.items():
        t = trace.get(qid)
        if t is None or not it["answerable"] or not it.get("gold_evidence"):
            continue
        gold = {(g["document_id"], g["page"]) for g in it["gold_evidence"]}

        def pages(ids):
            return {(c.split(":")[0], int(c.split(":")[1][1:])) for c in ids}

        rk = t.get("search_ranked") or []
        n += 1
        h5 += bool(gold & pages(rk[:5]))
        h20 += bool(gold & pages(rk[:20]))
    return (h5 / n, h20 / n, n) if n else (None, None, 0)


def estimate_tokens(trace, store):
    ch = [sum(len(x) for x in _texts(store, _ctx_ids(t))) for t in trace.values()]
    return (sum(ch) / len(ch)) if ch else None


def real_tokens(recs):
    tot = [
        sum(
            c.get("input_tokens", 0) + c.get("output_tokens", 0)
            for c in r.get("llm_calls", [])
            if not c.get("cached")
        )
        for r in recs.values()
    ]
    tot = [x for x in tot if x]
    return (sum(tot) / len(tot)) if tot else None


def citation_invariants(recs, api_cfg, store):
    """각 기록을 실제 API 변환에 통과시켜 근거 ⊆ retrieved(+동반), 근거 ≤ 5, retrieved ≤ 20 위반 수를 센다."""
    from brag.app.convert import to_response

    from .api_replay import rebuild

    bad = 0
    cfg = {**api_cfg, "companion_footnotes": True}
    for r in recs.values():
        resp, _ = to_response(rebuild(r), cfg, store.get, store.footnotes)
        pages = {int(x.split("#p")[1].split("#")[0]) for x in resp.retrieved_chunk_ids}
        if len(resp.evidence) > 5 or len(resp.retrieved_chunk_ids) > 20:
            bad += 1
        elif resp.evidence and not {e.pdf_page for e in resp.evidence} <= pages:
            bad += 1
    return bad


def run_g1(
    eval_path: Path,
    run: Path,
    base_run: Path | None,
    chunks: Path,
    facts: Path | None,
    api_cfg: dict | None,
) -> tuple[list[tuple[str, str, str]], dict]:
    from brag.generate.store import ChunkStore

    items = load_eval(eval_path)
    store = ChunkStore.from_jsonl(chunks)
    recs, trace = load_records(run), load_trace(run)
    brecs, btrace = (load_records(base_run), load_trace(base_run)) if base_run else ({}, {})
    rows: list[tuple[str, str, str]] = []
    data: dict = {}
    skip = error_qids(recs) | error_qids(
        brecs
    )  # 둘 중 하나라도 실행 오류인 문항은 근거 비교에서 뺀다

    def add(name, status, detail):
        rows.append((name, status, detail))

    if skip:
        add(
            "실행 오류 문항(비교 제외)",
            "정보",
            f"{sorted(skip)} — 시간 초과·검색/생성 오류(컨텍스트 없음). 근거 품질 결함이 아니라 실행 환경 문제일 수 있다",
        )
    # 1 필수 근거 확보율 / 3 정보 손실
    if not trace:
        add("필수 근거 확보율", "미검증", "후보 trace.jsonl 없음")
    else:
        rate, have, total = required_fact_rate(items, trace, store, skip)
        data["required_fact_rate"] = rate
        if btrace:
            brate, bhave, _ = required_fact_rate(items, btrace, store, skip)
            lost = sorted(bhave - have)
            data["facts_lost_vs_base"] = len(lost)
            add(
                "필수 근거 확보율",
                "PASS"
                if rate is not None and brate is not None and rate >= brate - 1e-9
                else "FAIL",
                f"후보 {rate:.3f} / 기준선 {brate:.3f} (판정 가능 {total})",
            )
            add(
                "압축 정보 손실",
                "PASS" if not lost else "FAIL",
                f"기준선에 있던 필수 사실이 후보에서 사라진 수 {len(lost)}"
                + (f" 예: {lost[:2]}" if lost else ""),
            )
        else:
            add("필수 근거 확보율", "정보", f"{rate:.3f} (판정 가능 {total}, 기준선 없음)")
            add("압축 정보 손실", "미검증", "기준선 run 없음")
    if trace and btrace:
        lex = lexical_losses(items, btrace, trace, store, skip)
        data["lexical_losses"] = len(lex)
        add(
            "서술형 필수 사실 어휘 손실",
            "PASS" if not lex else "FAIL",
            f"기준선에는 있던 어휘가 크게 줄어든 필수 사실 {len(lex)}"
            + (f" 예: {lex[:2]}" if lex else ""),
        )
    # 2 사실 행 탈락(필수 사실을 담은 행이 빠져 그 사실이 후보 컨텍스트에서 사라졌을 때만 FAIL, 그 밖의 탈락은 정보)
    if trace and btrace:
        dropped = lost_rows = 0
        for qid, t in trace.items():
            b = btrace.get(qid)
            if b is None or qid in skip or "context" not in t or "context" not in b:
                continue
            it = items.get(qid)
            fact_tokens = (
                [numeric_tokens(f) for f in (it.get("key_facts") or [])]
                if it and it["answerable"]
                else []
            )
            cand_body = " ".join(_texts(store, _ctx_ids(t))).replace(",", "")
            for i in {
                i
                for i in _ctx_ids(b)
                if (c := store.get(i)) is not None and c.chunk_type == "table_row"
            } - set(_ctx_ids(t)):
                dropped += 1
                body = store.get(i).text.replace(",", "")
                if any(
                    toks and all(x in body for x in toks) and not all(x in cand_body for x in toks)
                    for toks in fact_tokens
                ):
                    lost_rows += 1
        data["table_rows_dropped"], data["table_rows_lost_required"] = dropped, lost_rows
        add(
            "사실 행(table_row) 탈락",
            "PASS" if lost_rows == 0 else "FAIL",
            f"기준선 대비 탈락 {dropped}행 중 필수 사실 손실을 동반한 행 {lost_rows}",
        )
    else:
        add("사실 행(table_row) 탈락", "미검증", "후보·기준선 trace 필요")
    # 4 결정론 추론 적용률 / 5 매칭
    reasons: Counter = Counter()
    n_trace = 0
    for t in trace.values():
        rs = t.get("reason")
        if rs is not None:
            n_trace += 1
            reasons["적용" if rs.get("applicable") else rs.get("reason", "?")] += 1
    if n_trace:
        data["reasoning_from_trace"] = dict(reasons)
        add("결정론 추론 적용률", "정보", f"trace 기록 {n_trace}문항: {dict(reasons)}")
    if facts is not None and facts.exists():
        from brag.models import in_scope_codes
        from brag.reason.engine import FactStore, analyze_ex, evaluate
        from brag.reason.guard import negated_confirmed
        from brag.reason.match import asked_dims, compatible, fact_dims

        fs = FactStore.load(facts)
        off: Counter = Counter()
        partial = bad_match = 0
        negated: list[tuple[str, str, str]] = []
        for it in items.values():
            plan, info = analyze_ex(it["question"], in_scope_codes(it["question"]), fs)
            off["적용" if plan else info["reason"]] += 1
            partial += bool(plan and (plan.dropped or plan.uncovered))
            r = recs.get(it["qid"]) if recs else None
            if plan and r and r.get("status") == "answered":
                for n in negated_confirmed(r.get("answer") or "", evaluate(plan, fs)):
                    negated.append((it["qid"], n["model"] + "|" + n["clause"], n["sentence"]))
            if plan:  # 적용된 계획의 항목은 모두 질문이 묻는 속성 차원과 맞아야 한다
                asked = asked_dims(it["question"])
                for cl in (c for c in plan.clauses if not c.aux):
                    dims = set()
                    for m in fs.models:
                        for cell in fs.find(m, cl):
                            dims |= fact_dims(cell.attr, cell.unit, cell.value)
                    bad_match += not compatible(asked, dims)
        data["reasoning_offline"] = dict(off)
        if not n_trace:
            add("결정론 추론 적용률", "정보", f"오프라인 계산 {sum(off.values())}문항: {dict(off)}")
        add(
            "질문·속성 매칭",
            "PASS" if bad_match == 0 else "FAIL",
            f"적용 계획 중 차원 불일치 항목 {bad_match}; 차원 불일치/부분 조건 fallback {off.get('dim_mismatch', 0) + off.get('partial_condition', 0)}, 일부 요구만 판단(조회) {partial}",
        )
        if recs:
            data["negated_confirmed"] = negated
            add(
                "근거 있는 사실 부정(휴리스틱)",
                "PASS" if not negated else "FAIL",
                f"확인됨 요구를 값 없이 부정한 답변 문장 {len(negated)}건"
                + (
                    f" 예: {negated[0][0]} {negated[0][1]} «{negated[0][2][:60]}»"
                    if negated
                    else ""
                )
                + " — 문자열 휴리스틱(의심 사례, 의미 판정 아님)",
            )
    else:
        add("질문·속성 매칭", "미검증", "사실 저장소(--facts) 없음")
    # 6 인용 변환 불변식
    if recs and api_cfg is not None and all("retrieval" in r for r in recs.values()):
        bad = citation_invariants(recs, api_cfg, store)
        data["citation_invariant_violations"] = bad
        add("API 인용 변환 불변식", "PASS" if bad == 0 else "FAIL", f"위반 {bad}/{len(recs)}")
    else:
        add("API 인용 변환 불변식", "미검증", "기록에 retrieval 단계 없음")
    # 7 토큰
    rt, brt = real_tokens(recs), real_tokens(brecs) if brecs else None
    if rt is not None:
        d = f" (기준선 {brt:.0f}, {rt / brt - 1:+.1%})" if brt else ""
        add("토큰(실측 재사용)", "정보", f"문항당 {rt:.0f}{d}")
        data["tokens_per_q"] = rt
    est = estimate_tokens(trace, store) if trace else None
    best = estimate_tokens(btrace, store) if btrace else None
    if est is not None:
        d = f" (기준선 {best:.0f}자, {est / best - 1:+.1%})" if best else ""
        add("컨텍스트 글자(추정, 실제 성능 아님)", "정보", f"문항당 {est:.0f}자{d}")
        data["context_chars"] = est
    if rt is None and est is None:
        add("토큰", "미검증", "기록·trace 없음")
    # 8 검색 회귀
    h5, h20, n = search_hits(items, trace)
    if n:
        bh5, bh20, _ = search_hits(items, btrace)
        d = f" (기준선 {bh5:.3f}/{bh20:.3f})" if bh5 is not None else ""
        add(
            "검색 Hit@5/Hit@20(정답 쪽)",
            "정보",
            f"{h5:.3f}/{h20:.3f} n={n}{d} — 단독 탈락 기준 아님",
        )
    else:
        add("검색 Hit@5/Hit@20(정답 쪽)", "미검증", "trace.search_ranked 없음")
    return rows, data
