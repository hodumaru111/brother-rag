"""근거 손실 단계 추적(무료 오프라인, API·임베딩 0). 기존 r_study 하이브리드 실행 결과(run_AF_nr_k5.json: 리랭커 없는 동일 후보 순서)를 재사용한다.
단계: 검색 Top5(search_ranked) → 파이프라인 최종 컨텍스트(base) → F12 → F10 → 확장 → F13 최종. 각 단계에서 정답 쪽 포함(hit/full)·핵심 사실·절차 단계 회수를 같은 정의(ablate.measure)로 계산해
'실제 탈락 / 신규 회수 / 순손실'을 구분한다. 사용: python -m af_ultimate.e_trace <r_study 출력 폴더> [출력 json] [--flags EP0|EP1|...]"""

import json
import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization")
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
from af_ultimate import ablate as AB  # noqa: E402
from af_ultimate.assembler import Assembler, Unit  # noqa: E402
from af_ultimate.citation import AnchorIndex, is_evidence_only  # noqa: E402
from af_ultimate.relidx import RelIndex  # noqa: E402

REL = None  # main 에서 RelIndex 로 채움(오프라인 평가에서 복원·제거 근거가 정답 쪽을 덮는지 확인용)
LITE = ({"F10", "F12", "F13"}, "lite")
BAL = ({"F08", "F09", "F10", "F11", "F12", "F13"}, "balanced")
ACC = ({"F08", "F09", "F10", "F11", "F12", "F13"}, "accuracy")
EP = {  # 후보 → (플래그, 프리셋). F14 는 같은 플래그 집합에 "F14" 만 추가(단일 변수)
    "EP0": LITE,
    "EP1": (LITE[0] | {"F14"}, "lite"),
    "EP2": ACC,
    "EP3": (ACC[0] | {"F14"}, "accuracy"),
    "EP4": BAL,
    "EP5": (BAL[0] | {"F14"}, "balanced"),
}
# 새 실행의 사용 범위: 팀 DEV30 중 정답 근거가 있는 27문항. DEV_PUBLIC10(8)·그 밖 150문항은 사용하지 않는다(docs 부록 F)
APPROVED = {"DEV30"}
KEYS = ("hit_any", "full_any", "kf_cov", "fact_hit", "steps_hit", "tok_est")


def approved_meta():
    """사용 승인이 확인된 범위(저장소 eval/dev_team.jsonl 의 팀 DEV30)만 읽는다. DEV_PUBLIC10 은 개발용 공개 문항이나 명시적 사용 승인 기록을 찾지 못해 새 실행에서 제외한다. 문항 유형·핵심 사실·정답 근거는 이 파일에서만 가져온다(초안·홀드아웃·탐침·MOCK100 파일은 열지 않음)."""
    meta, text = {}, {}
    for f, lab in (("dev_team.jsonl", "DEV30"),):
        for ln_ in open(REPO / "eval" / f, encoding="utf-8"):
            if not ln_.strip():
                continue
            r = json.loads(ln_)
            if r.get("answerable", True) and r.get(
                "gold_evidence"
            ):  # 근거 없는 문항은 Hit/Full 분모에서 제외
                meta[(lab, r["qid"])] = {"cat": r["category"], "facts": r.get("key_facts") or []}
                text[(lab, r["qid"])] = r["question"]
    return meta, text


def load(out):
    """r_study 실행 결과(185문항 기록)에서 승인 문항만 남긴다. 기록 파일은 한 파일이라 통째로 읽히지만 승인 외 문항은 즉시 버리고 분석·집계하지 않는다."""
    meta, text = approved_meta()
    rows = [
        r
        for r in json.loads((Path(out) / "run_AF_nr_k5.json").read_text(encoding="utf-8"))
        if (r["set"], r["qid"]) in meta
    ]
    cap = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {(r["set"], r["qid"]): r for r in cap["rows"] if (r["set"], r["qid"]) in meta}
    bad = [k for k in meta if k not in byq or byq[k]["question"] != text[k]]
    assert not bad, f"기록 문항 텍스트가 평가셋 파일과 다름: {bad[:3]}"  # 출처 일치 확인
    d0 = {}
    for ln_ in open(WORK / "D0-baseline/chunks.jsonl", encoding="utf-8"):
        c = json.loads(ln_)
        d0[(c["document_id"], c["page_start"])] = c["text"]
    return rows, byq, d0, meta


def units_of(rel, ids):
    return [Unit(chunk=rel.ev[i]) for i in ids if i in rel.ev]


def meas(rel, d0, meta, q, us, models):
    m = AB.measure(q, us, rel, d0, meta, models)
    return {k: m[k] for k in KEYS} | {"leak": m["leak_units"], "n": len(us)}


def stage_table(rel, d0, meta_all, byq, rows, flags, pre):
    """문항별 단계 지표 + 최종 조립 결과. 조립기는 log['stage_ids'] 로 단계 ID 를 돌려준다."""
    out = {}
    anchors = AnchorIndex(rel.ev)
    for r in rows:
        key = (r["set"], r["qid"])
        q = byq[key]
        meta = meta_all.get(key, {"cat": "?", "facts": []})
        base = [rel.ev[i] for i in r["context"] if i in rel.ev]
        cands = [rel.ev[i] for i in r["ranked"] if i in rel.ev and i not in set(r["context"])]
        t0 = time.perf_counter()
        res = Assembler(rel, flags, pre).assemble(
            r["question"], r["models"], base, cands, ranked_ids=r["search_ranked"]
        )
        t_ms = (time.perf_counter() - t0) * 1000
        st = res.log["stage_ids"]
        by_id = {u.id: u for u in res.units}
        stages = {"search_top5": units_of(rel, r["search_ranked"][:5])}
        stages["base"] = units_of(rel, st["base"])
        for nm in ("f14", "f12", "f10", "expand"):
            if nm in st:
                stages[nm] = [
                    by_id.get(i) or Unit(chunk=rel.ev[i])
                    for i in st[nm]
                    if i in rel.ev or i in by_id
                ]
        stages["final"] = res.units
        out[key] = {
            "set": r["set"],
            "q": q,
            "meta": meta,
            "log": res.log,
            "t_ms": t_ms,
            "rid": list(r["search_ranked"][: len(r["context"])]),
            "final_ids": [u.id for u in res.units],
            "anchor_ok": all(
                (not is_evidence_only(u.id)) or anchors.anchor(u.chunk) is not None
                for u in res.units
            ),  # 근거 전용 단위는 같은 쪽·모델의 색인 청크로 치환 가능해야 함(citation.AnchorIndex)
            "m": {n: meas(rel, d0, meta, q, us, q["models"]) for n, us in stages.items()},
        }
    return out


def transitions(tab, a, b, keyset=None):
    """a→b 단계에서 문항별 hit/full/사실/절차 변화를 '탈락(loss)·신규 회수(gain)·순손실(net)'로 센다."""
    res = Counter()
    ex = defaultdict(list)
    for key, v in tab.items():
        if keyset is not None and v["set"] not in keyset:
            continue
        if a not in v["m"] or b not in v["m"]:
            continue
        ma, mb = v["m"][a], v["m"][b]
        res["n"] += 1
        for k in ("hit_any", "full_any"):
            lost, gained = ma[k] and not mb[k], mb[k] and not ma[k]
            res[f"{k}_lost"] += lost
            res[f"{k}_gained"] += gained
            if lost and len(ex[k]) < 4:
                ex[k].append(f"{key[1]}")
        for k in ("kf_cov", "fact_hit", "steps_hit"):
            res[f"{k}_delta"] += mb[k] - ma[k]
            res[f"{k}_q_worse"] += mb[k] < ma[k]
            res[f"{k}_q_better"] += mb[k] > ma[k]
        res["tok_delta"] += mb["tok_est"] - ma["tok_est"]
        res["leak_delta"] += mb["leak"] - ma["leak"]
    n = max(res["n"], 1)
    return {k: (round(v / n, 1) if k == "tok_delta" else v) for k, v in res.items()} | {
        "examples": dict(ex)
    }


def compare(ta, tb, keyset=None):
    """같은 문항·같은 후보 순서에서 두 조립 결과의 최종 컨텍스트 비교(개선/회귀 문항 포함)."""
    c = Counter()
    toks_a, toks_b, ex = [], [], defaultdict(list)
    ta_ms = tb_ms = 0.0
    for key, a in ta.items():
        if keyset is not None and a["set"] not in keyset:
            continue
        b = tb[key]
        ma, mb = a["m"]["final"], b["m"]["final"]
        c["n"] += 1
        toks_a.append(ma["tok_est"])
        toks_b.append(mb["tok_est"])
        ta_ms += a["t_ms"]
        tb_ms += b["t_ms"]
        for k in ("hit_any", "full_any", "kf_cov", "fact_hit", "steps_hit"):
            c[f"{k}_A"] += ma[k]
            c[f"{k}_B"] += mb[k]
            c[f"{k}_better"] += mb[k] > ma[k]
            c[f"{k}_worse"] += mb[k] < ma[k]
            if mb[k] != ma[k] and len(ex[k]) < 6:
                ex[k].append(f"{key[1]}:{int(ma[k])}->{int(mb[k])}")
        c["tok_B_gt_A_q"] += mb["tok_est"] > ma["tok_est"]
        c["tok_B_gt_A_max_excess"] = max(c["tok_B_gt_A_max_excess"], mb["tok_est"] - ma["tok_est"])
        c["leak_A"] += ma["leak"]
        c["leak_B"] += mb["leak"]
        c["anchor_bad_A"] += not a[
            "anchor_ok"
        ]  # 근거 전용 단위(91~95xxx)는 색인에 없어 인용 앵커 치환 대상 — A/B 동일해야 함
        c["anchor_bad_B"] += not b["anchor_ok"]
        c["f14_restored_not_in_index"] += sum(
            x["in"] not in REL.ev for x in (b["log"].get("f14") or {}).get("swapped", [])
        )
        core = set(a["rid"])
        for nm, t in (("A", a), ("B", b)):
            ids = set(t["final_ids"])
            for u in t["log"].get("dropped", []):
                ids.add(u["id"])  # F10 이 다른 단위에 합친 근거는 유지로 본다
            c[f"core_kept_{nm}"] += len(core & ids)
        c["core_total"] += len(core)
        sw = (b["log"].get("f14") or {}).get("swapped", [])
        c["swapped"] += len(sw)
        # 복원한 근거 중 정답 쪽을 덮는 것(오프라인 평가용, 런타임 로직은 Gold 를 쓰지 않음)
        gold = {tuple(g) for grp in b["q"]["groups"] for g in grp}
        for x in sw:
            for tag, cid in (("restored", x["in"]), ("removed", x["out"])):
                ch = REL.ev.get(cid)
                over = ch is not None and any(AB.covers(Unit(chunk=ch), g) for g in gold)
                c[f"{tag}_gold" if over else f"{tag}_nongold"] += 1
    n = max(c["n"], 1)
    return dict(c) | {
        "tok_mean_A": round(sum(toks_a) / n, 1),
        "tok_mean_B": round(sum(toks_b) / n, 1),
        "tok_max_A": max(toks_a or [0]),
        "tok_max_B": max(toks_b or [0]),
        "asm_ms_mean_A": round(ta_ms / n, 2),
        "asm_ms_mean_B": round(tb_ms / n, 2),
        "examples": dict(ex),
    }


def main():
    out = sys.argv[1]
    dest = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else None
    which = sys.argv[sys.argv.index("--flags") + 1].split(",") if "--flags" in sys.argv else ["EP0"]
    rows, byq, d0, meta_all = load(out)
    rel = RelIndex(WORK, REPO)
    global REL
    REL = rel
    tabs = {}
    res = {"n": len(rows), "sets": dict(Counter(r["set"] for r in rows)), "cand": {}}
    for nm in which:
        flags, pre = EP[nm]
        tab = stage_table(rel, d0, meta_all, byq, rows, flags, pre)
        tabs[nm] = tab
        c = {}
        for scope, ks in (("DEV30(answerable 27)", APPROVED),):
            c[scope] = {
                f"{a}->{b}": transitions(tab, a, b, ks)
                for a, b in (
                    ("search_top5", "base"),
                    ("base", "f14"),
                    ("base", "f12"),
                    ("f12", "f10"),
                    ("f10", "expand"),
                    ("base", "final"),
                )
            }
        if "F14" in flags:
            fl = Counter()
            for v in tab.values():
                f = v["log"].get("f14") or {}
                fl["swapped"] += len(f.get("swapped", []))
                fl["q_swapped"] += bool(f.get("swapped"))
                for x in f.get("kept", []) + f.get("skipped", []):
                    fl[(x if isinstance(x, str) else x["why"])] += 1
            c["f14_log"] = dict(fl)
        res["cand"][nm] = c
    if "--compare" in sys.argv:
        a, b = sys.argv[sys.argv.index("--compare") + 1].split(",")
        res["compare"] = {
            f"{a} vs {b} {sc}": compare(tabs[a], tabs[b], ks)
            for sc, ks in (("approved", APPROVED),)
        }
        for k, v in res["compare"].items():
            print("##", k, json.dumps(v, ensure_ascii=False))
    if dest:
        Path(dest).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    for nm, c in res["cand"].items():
        print(f"## {nm} f14_log={c.get('f14_log')}")
        for scope, d in c.items():
            if scope == "f14_log":
                continue
            print(f"== {nm} {scope}")
            for tr, v in d.items():
                print(
                    f"  {tr}: n={v.get('n')} hit -{v.get('hit_any_lost', 0)}/+{v.get('hit_any_gained', 0)} "
                    f"full -{v.get('full_any_lost', 0)}/+{v.get('full_any_gained', 0)} "
                    f"kf {v.get('kf_cov_delta', 0):+} fact {v.get('fact_hit_delta', 0):+} "
                    f"steps {v.get('steps_hit_delta', 0):+} tok {v.get('tok_delta', 0):+} leak {v.get('leak_delta', 0):+}"
                )


if __name__ == "__main__":
    main()
