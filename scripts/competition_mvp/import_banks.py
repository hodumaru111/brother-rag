"""Register question banks (Day-4 Reasoning30, MIX-100 v2, V6 TEST 202) into the existing competition-bank-1 schema.

Run (Lab venv):  .venv\\Scripts\\python.exe scripts\\competition_mvp\\import_banks.py [--downloads <dir>] [--approver <name>]
- Never modifies the originals; verifies source SHA256 first (mismatch -> stop and report).
- Non-blind banks -> scripts/competition_mvp/banks/ (committable). Blind sets (reason30b, max15, max15b) -> .cache/evaluation-lab/blind-banks/ (git-ignored, never committed).
- Writes per bank: <ID>.bank.json (engine schema), <ID>.registry.json (every original column + normalization + exclusion reasons),
  <ID>.review.json (Gold review: only the approval the user actually delivered), plus catalog / provenance / duplicate report.
- Does NOT fabricate B/C approvals. Independent-evidence level is recorded separately (APPROVAL_PROVENANCE.json).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from brag.evaluate.lab import competition_exam as CE  # noqa: E402
from brag.evaluate.lab.corpus import digest  # noqa: E402
from brag.models import TARGET_MODELS  # noqa: E402,F401

BANKS = ROOT / "scripts" / "competition_mvp" / "banks"
BLIND = ROOT / ".cache" / "evaluation-lab" / "blind-banks"
EXPECT = {
    "brother_mix_100_v2_reasoning_questions.md": "a652801e307ff33bbd9b791b25cd305cd26ea8c5e7d05d3c3f1aa9e940ada08a",
    "brother_mix_100_v2_reasoning_answer_key.md": "80f2aa992bbfb2dec3aea1fd7fbc00b924fec06a485d3005ff364f08ca28696a",
    "v6_test_questions_1126.xlsx": "e317edec8c717f7991fbe72c5ec8bc660464f5843031da49856132d5965f2df4",
}
DOCMAP = {
    "inkjet_ko": "MAN-INKJET-CVT830",
    "laser_ko": "MAN-LASER-CVL2508",
    "inkjet_qsg_ko": "QSG-INKJET-CVT830",
    "laser_qsg_ko": "QSG-LASER-CVL2480",
}
INKJET = ["DCP-T530DW", "DCP-T730DW", "DCP-T830DW", "DCP-T835DW", "MFC-T930DW"]
LASER = ["HL-L2464DW", "DCP-L2605DW", "DCP-L2640DW", "MFC-L2805DW", "MFC-L2885DW"]
MODELS = INKJET + LASER
V6_CAT = {
    "spec": "spec",
    "howto": "howto",
    "model_diff": "disambiguation",
    "complex": "compound",
    "multi_constraint": "compound",
    "no_evidence": "no_evidence",
}
V6_LAB = {
    "spec": "single_spec",
    "howto": "usage_setup",
    "model_diff": "model_compare",
    "complex": "multi_evidence",
    "multi_constraint": "multi_evidence",
    "no_evidence": "no_evidence",
}
MIX_LAB = {
    "AND 조건": "model_compare",
    "OR 조건": "model_compare",
    "제외 조건": "model_compare",
    "최댓값·최솟값 비교": "model_compare",
    "조건 충돌": "model_compare",
    "다중 근거": "multi_evidence",
    "상황 판단": "usage_setup",
    "예외 조건": "table_footnote_exception",
    "절차 추론·조작": "usage_setup",
    "근거 부족": "no_evidence",
}
D4_CAT = {
    "AND/OR/NOT 복합 조건": "compound",
    "다중 문서·근거 결합": "compound",
    "모델 비교·최적 제품 추천": "disambiguation",
    "각주·예외·제한 조건": "compound",
    "다단계 절차·상황 판단": "howto",
    "모든 조건을 만족하는 모델 없음": "compound",
    "근거 부족·적절한 거부": "no_evidence",
}
D4_LAB = {
    "AND/OR/NOT 복합 조건": "multi_evidence",
    "다중 문서·근거 결합": "multi_evidence",
    "모델 비교·최적 제품 추천": "model_compare",
    "각주·예외·제한 조건": "table_footnote_exception",
    "다단계 절차·상황 판단": "usage_setup",
    "모든 조건을 만족하는 모델 없음": "multi_evidence",
    "근거 부족·적절한 거부": "no_evidence",
}
CORPUS = {
    "version": "BROTHER10-PUBLIC-v2",
    "manifest_sha256": "47c54f078e9ed93073333d13db496acde50310a05fb9c7c865bd7c5dad77a971",
    "chunks_sha256": None,
    "chunking_version": "SOURCE_ONLY_NOT_EXECUTION",
    "index_version": "SOURCE_ONLY_NOT_EXECUTION",
}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


TROUBLE = (
    "오류",
    "문제",
    "해결",
    "안 될",
    "않을",
    "않는",
    "표시되",
    "청소",
    "인쇄 품질",
    "재설정",
    "초기화",
    "걸렸",
    "막힘",
    "끊",
    "번지",
    "줄",
    "경고",
    "점검",
)


def refine_lab(lab, question):
    """howto/usage items whose question is about a fault/maintenance symptom -> troubleshooting (keyword heuristic, team hypothesis)."""
    return (
        "troubleshooting" if lab == "usage_setup" and any(k in question for k in TROUBLE) else lab
    )


def models_in(text):
    return [m for m in MODELS if m in text]


def family_models(text):
    ms = models_in(text)
    if ms:
        return ms, "mentioned_in_text"
    ink, las = "잉크젯" in text, "레이저" in text
    if ink and not las:
        return list(INKJET), "family_keyword_inkjet"
    if las and not ink:
        return list(LASER), "family_keyword_laser"
    return list(MODELS), "scope_unspecified_all_10_targets"


def row(
    qid,
    question,
    cat,
    lab,
    diff,
    models,
    answerable,
    gold,
    facts,
    pages,
    source_id,
    author,
    source="team",
):
    item = {
        "qid": qid,
        "question": question,
        "category": cat,
        "target_models": models,
        "answerable": answerable,
        "gold_answer": gold,
        "key_facts": [f for f in facts] if answerable else [],
        "gold_evidence": [{"document_id": d, "page": p} for d, p in pages] if answerable else [],
        "source": source,
        "author": author,
    }
    fl = (
        [
            {
                "fact_id": f"f{i + 1}",
                "text": t,
                "support_options": [[f"{d}#p{p}" for d, p in pages]],
            }
            for i, t in enumerate(facts)
        ]
        if answerable
        else []
    )
    return {
        "item": item,
        "difficulty": diff,
        "lab_category": lab,
        "facts": fl,
        "source_id": source_id,
        "source_review": "SOURCE_VERIFIED",
    }


def build_bank(rows, registry, name):
    """Keep every row that satisfies the engine schema; list the rest with reasons (nothing silently dropped)."""
    ok, excluded, seen = [], [], set()
    from brag.schemas import EvalItem

    for r in rows:
        try:
            EvalItem.model_validate(r["item"])
            h = CE.question_hash(r["item"]["question"])
            if h in seen:
                raise ValueError("duplicate_question_within_set")
            seen.add(h)
            ok.append(r)
        except Exception as exc:  # noqa: BLE001
            excluded.append({"qid": r["item"]["qid"], "reason": str(exc).replace("\n", " ")[:200]})
    bank = {
        "schema": "competition-bank-1",
        "scope": "SELF_EVALUATION",
        "corpus": CORPUS,
        "items": ok,
    }
    if ok:
        CE.validate_bank(bank)
    for reg in registry:
        reg["engine_status"] = (
            "EXCLUDED_BY_ENGINE_SCHEMA"
            if reg["qid"] in {e["qid"] for e in excluded}
            else "IN_ENGINE_BANK"
        )
        reg["engine_exclusion_reason"] = next(
            (e["reason"] for e in excluded if e["qid"] == reg["qid"]), None
        )
    return bank, excluded


def parse_mix(qpath, apath):
    qs = {
        m.group(1): (m.group(2), m.group(3).strip())
        for m in re.finditer(
            r"\*\*(MIX2-\d{3})\.\*\*\s*\[(상|중|하)\]\s*(.+)", qpath.read_text(encoding="utf-8")
        )
    }
    text = apath.read_text(encoding="utf-8")
    blocks = re.split(r"\n(?=\*\*MIX2-\d{3}\.\*\*)", text)
    ans = {}
    for b in blocks:
        m = re.match(r"\*\*(MIX2-\d{3})\.\*\*\s*\[(상|중|하)\]\s*(.+?)(?:\n|$)", b)
        if not m:
            continue
        typ = re.search(r"- 평가 유형 (.+)", b)
        ev = re.search(r"- 근거 (.+)", b)
        ans[m.group(1)] = {
            "diff": m.group(2),
            "answer": m.group(3).strip(),
            "type": typ.group(1).strip() if typ else None,
            "evidence_raw": ev.group(1).strip() if ev else None,
            "pages": [(d, int(p)) for d, p in re.findall(r"`([A-Z0-9-]+)`\s*p\.(\d+)", ev.group(1))]
            if ev
            else [],
        }
    assert set(qs) == set(ans) and len(qs) == 100, (len(qs), len(ans))
    return qs, ans


def mix_rows(qpath, apath):
    qs, ans = parse_mix(qpath, apath)
    rows, reg = [], []
    for qid in sorted(qs):
        diff, question = qs[qid]
        a = ans[qid]
        assert a["diff"] == diff
        no_ev = a["type"] == "근거 부족"
        models, how = family_models(question)
        facts = [s for s in re.split(r"(?<=[.])\s+", a["answer"]) if s]
        r = row(
            qid,
            question,
            "no_evidence" if no_ev else ("howto" if a["type"] == "절차 추론·조작" else "compound"),
            refine_lab(MIX_LAB[a["type"]], question),
            diff,
            [] if no_ev else models,
            not no_ev,
            a["answer"],
            facts,
            a["pages"],
            "mix100-v2:" + qid,
            "MIX-100 v2 원본 작성자(문제지·답안지 md)",
        )
        rows.append(r)
        reg.append(
            {
                "qid": qid,
                "set": "mix100_v2",
                "blind": False,
                "original_type": a["type"],
                "difficulty": diff,
                "question": question,
                "gold_answer": a["answer"],
                "evidence_raw": a["evidence_raw"],
                "pages_pdf_1based": a["pages"],
                "expected_abstained": no_ev,
                "expected_evidence": [] if no_ev else "pages as listed",
                "target_models_derived": models,
                "target_models_rule": how,
                "key_facts_provenance": "mechanical sentence split of Gold answer",
                "lab_category_mapping": refine_lab(MIX_LAB[a["type"]], question),
                "mapping_note": "team hypothesis; original type preserved",
            }
        )
    return rows, reg


def v6_rows(xlsx):
    import openpyxl

    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    allrows = list(wb["전체"].iter_rows(values_only=True))
    hdr, data = allrows[0], allrows[1:]
    desc = [list(r) for r in wb["세트 설명"].iter_rows(values_only=True)]
    sets = {}
    for rec in data:
        d = dict(zip(hdr, rec, strict=True))
        sets.setdefault(d["세트"], []).append(d)
    out = {}
    for sname, recs in sets.items():
        rows, reg = [], []
        blind = recs[0]["블라인드"].startswith("예")
        for d in recs:
            qid, typ, q = d["문항ID"], d["유형"], d["질문"].strip()
            pages_raw = str(d["정답근거쪽"] or "")
            found = re.findall(
                r"(inkjet_qsg_ko|laser_qsg_ko|inkjet_ko|laser_ko)\s+p(\d+)", pages_raw
            )
            pages = list(dict.fromkeys((DOCMAP[a], int(b)) for a, b in found))
            no_ev = typ == "no_evidence"
            models = [m.strip() for m in str(d["대상모델"]).split("/") if m.strip()]
            lab = refine_lab(V6_LAB[typ], q)
            if pages and all(p[0].startswith("QSG") for p in pages) and not no_ev:
                lab = "qsg"
            gold = str(d["정답요점"]).strip() if d["정답요점"] else None
            r = row(
                qid,
                q,
                V6_CAT[typ],
                lab,
                "미지정",
                models,
                not no_ev,
                gold,
                [gold] if (gold and not no_ev) else [],
                pages,
                f"v6:{sname}:{qid}",
                "V6 원본 작성자(v6_test_questions_1126.xlsx)",
                "public" if qid.startswith("DEV-") else "team",
            )
            rows.append(r)
            reg.append(
                {
                    "qid": qid,
                    "set": sname,
                    "blind": blind,
                    "set_label_raw": d["세트"],
                    "blind_raw": d["블라인드"],
                    "original_type": typ,
                    "target_models_raw": d["대상모델"],
                    "question": q,
                    "gold_points_raw": d["정답요점"],
                    "evidence_raw": d["정답근거쪽"],
                    "pages_pdf_1based": pages,
                    "trap": d["함정"],
                    "solve_memo": d["풀이메모"],
                    "source_file": d["원본파일"],
                    "difficulty": "미지정(원본에 난이도 컬럼 없음, 임의 확정하지 않음)",
                    "expected_abstained": no_ev,
                    "empty_gold_is_refusal_not_omission": bool(no_ev and not gold),
                    "doc_id_mapping": DOCMAP,
                    "lab_category_mapping": lab,
                    "mapping_note": "team hypothesis; original type preserved",
                }
            )
        out[sname] = (rows, reg, blind)
    return out, desc


def day4_rows(path):
    b = json.loads(Path(path).read_text(encoding="utf-8"))
    rows, reg = [], []
    for it in b["items"]:
        ptype = it["primary_type"]
        no_ev = ptype == "근거 부족·적절한 거부"
        facts = [f["text"] for f in it["facts"]]
        pages = []
        for f in it["facts"]:
            for opt in f["support_options"]:
                for ref in opt:
                    d, p = ref.split("#p")
                    pages.append((d, int(p)))
        pages = list(dict.fromkeys(pages))
        lab = refine_lab(D4_LAB[ptype], it["question"])
        if pages and all(p[0].startswith("QSG") for p in pages):
            lab = "qsg"
        r = row(
            it["qid"],
            it["question"],
            D4_CAT[ptype],
            lab,
            it["difficulty"],
            it["target_models"],
            not no_ev,
            it["gold_answer_candidate"],
            facts,
            pages,
            "day4:" + it["source"],
            "전예진(A, AI 보조 출제)",
        )
        # keep each fact's own support_options (AND/OR) as written in the candidate bank
        if not no_ev:
            for fr, f in zip(r["facts"], it["facts"], strict=True):
                fr["support_options"] = f["support_options"]
        rows.append(r)
        reg.append(
            {
                "qid": it["qid"],
                "set": "day4_reasoning30",
                "blind": False,
                "original_type": ptype,
                "difficulty": it["difficulty"],
                "question": it["question"],
                "gold_answer": it["gold_answer_candidate"],
                "source": it["source"],
                "review_status_before": it["review_status"],
                "revision_history": it.get("revision_history"),
                "spacing_fix_candidate": it.get("spacing_fix_candidate"),
                "lab_category_mapping": lab,
            }
        )
    return rows, reg


def write(path, obj):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--downloads", default=str(Path.home() / "Downloads"))
    ap.add_argument("--approver", default="전예진")
    ap.add_argument("--day4", default=str(BANKS / "DAY4_REASONING_30_CANDIDATE_BANK.json"))
    a = ap.parse_args()
    dl = Path(a.downloads)
    hashes = {}
    for name, want in EXPECT.items():
        p = dl / name
        if not p.exists():
            raise SystemExit(f"[중단] 원본 파일이 없습니다: {p}")
        hashes[name] = sha(p)
        if hashes[name] != want:
            raise SystemExit(
                f"[중단] SHA256 불일치: {name}\n  기대 {want}\n  실제 {hashes[name]}\n승인 대상 파일로 판단하지 않고 등록하지 않았습니다."
            )
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    authority = {
        "scope": "SELF_EVALUATION",
        "authorized_reviewers": {a.approver: "A"},
        "required_roles": ["A"],
    }
    write(BANKS / "GOLD_AUTHORITY_A_ONLY.json", authority)
    registered = {}
    plan = []  # (id, label, rows, reg, blind, set_key, source_files, indep)
    mrows, mreg = mix_rows(
        dl / "brother_mix_100_v2_reasoning_questions.md",
        dl / "brother_mix_100_v2_reasoning_answer_key.md",
    )
    plan.append(
        (
            "MIX100_V2",
            "MIX-100 v2",
            mrows,
            mreg,
            False,
            "mix100_v2",
            [
                "brother_mix_100_v2_reasoning_questions.md",
                "brother_mix_100_v2_reasoning_answer_key.md",
            ],
            "B 의 PR#128 코멘트(2026-11-26T06:33:03Z)가 MIX-100 v2 답안지 원문 검수 완료·오류 0건을 보고(문항 ID별 승인 기록 아님)",
        )
    )
    drows, dreg = day4_rows(a.day4)
    plan.append(
        (
            "DAY4_REASONING30",
            "Day-4 Reasoning30",
            drows,
            dreg,
            False,
            "day4_reasoning30",
            ["DAY4_REASONING_30_CANDIDATE_BANK.json"],
            "B 코멘트(2026-11-26T06:33:03Z) 주제별 원문 일치 보고 + R-001 수정 제안(반영). T-033/T-040/T-041 은 C 의 PR#52 정식 APPROVED(2026-11-22T15:36:15Z)와 B 코멘트(2026-11-23T00:37:18Z)가 있으나 문항 단위 Gold 계약 연결은 아님. 나머지 문항은 독립 증빙 없음",
        )
    )
    v6, desc = v6_rows(dl / "v6_test_questions_1126.xlsx")
    label = {
        "dev112": "V6 DEV112",
        "reason30": "V6 Reason30",
        "reason30b": "V6 Reason30B",
        "max15": "V6 MAX15",
        "max15b": "V6 MAX15B",
    }
    for s, (rows, reg, blind) in v6.items():
        plan.append(
            (
                "V6_" + s.upper(),
                label[s],
                rows,
                reg,
                blind,
                s,
                ["v6_test_questions_1126.xlsx"],
                "독립 검수 증빙을 이 작업에서 확인하지 못함(A 승인 전달만)",
            )
        )
    catalog, prov = [], []
    for bid, lab, rows, reg, blind, skey, srcs, indep in plan:
        bank, excluded = build_bank(rows, reg, bid)
        outdir = BLIND if blind else BANKS
        write(outdir / f"{bid}.bank.json", bank)
        write(
            outdir / f"{bid}.registry.json",
            {
                "schema": "bank-registry-1",
                "bank_id": bid,
                "source_files": srcs,
                "source_sha256": {s: hashes.get(s) for s in srcs},
                "excluded_by_engine": excluded,
                "items": reg,
            },
        )
        review = {
            "scope": "SELF_EVALUATION",
            "bank_fingerprint": digest(bank),
            "materials_authorized": True,
            "hidden_materials_excluded": True,
            "reviews": [
                {"reviewer": a.approver, "role": "A", "approved_at": now, "decision": "APPROVED"}
            ],
        }
        write(outdir / f"{bid}.review.json", review)
        types = Counter(r["lab_category"] for r in rows)
        catalog.append(
            {
                "id": bid,
                "label": lab,
                "set": skey,
                "blind": blind,
                "registered": len(rows),
                "in_engine_bank": len(bank["items"]),
                "excluded_by_engine": len(excluded),
                "excluded_reasons": dict(Counter(e["reason"][:60] for e in excluded)),
                "lab_categories": dict(types),
                "difficulty": dict(Counter(r["difficulty"] for r in rows)),
                "bank": f"{bid}.bank.json",
                "review": f"{bid}.review.json",
                "authority": "GOLD_AUTHORITY_A_ONLY.json",
                "registry": f"{bid}.registry.json",
                "location": "blind-local-only (.cache/evaluation-lab/blind-banks, not in Git)"
                if blind
                else "repo banks/",
                "bank_sha256": sha(outdir / f"{bid}.bank.json"),
                "approval": "A 승인 전달(사용자 메시지) 기록",
                "independent_evidence": indep,
            }
        )
        prov.append(
            {
                "bank": bid,
                "approval_event": {
                    "reviewer": a.approver,
                    "role": "A",
                    "approved_at": now,
                    "basis": "A 가 사용자 메시지로 전체 문항 승인 완료를 전달(이 시각은 등록 시각)",
                },
                "independent_evidence": indep,
                "fabricated_approvals": 0,
            }
        )
        registered[bid] = len(rows)
    # union of every non-blind approved bank (+Smoke4) for "승인 문항 종합 평가" / profile exams; duplicates dropped here only (originals untouched)
    smoke = json.loads((BANKS / "SMOKE4_APPROVED_BANK.json").read_text(encoding="utf-8"))
    pool = [("SMOKE4", smoke["items"])] + [
        (bid, rows) for bid, lab, rows, reg, blind, skey, srcs, indep in plan if not blind
    ]
    order = {"SMOKE4": 0, "DAY4_REASONING30": 1, "MIX100_V2": 2, "V6_DEV112": 3, "V6_REASON30": 4}
    pool.sort(key=lambda x: order.get(x[0], 9))
    union_rows, dropped, seen_q = [], [], {}
    for bid, rows in pool:
        for r in rows:
            h = CE.question_hash(r["item"]["question"])
            if h in seen_q:
                dropped.append({"qid": r["item"]["qid"], "bank": bid, "duplicate_of": seen_q[h]})
                continue
            seen_q[h] = f"{bid}:{r['item']['qid']}"
            union_rows.append(r)
    ubank = {
        "schema": "competition-bank-1",
        "scope": "SELF_EVALUATION",
        "corpus": CORPUS,
        "items": union_rows,
    }
    CE.validate_bank(ubank)
    write(BANKS / "ALL_APPROVED_NONBLIND.bank.json", ubank)
    write(
        BANKS / "ALL_APPROVED_NONBLIND.registry.json",
        {
            "schema": "bank-registry-1",
            "bank_id": "ALL_APPROVED_NONBLIND",
            "members": [p[0] for p in pool],
            "dropped_duplicates": dropped,
        },
    )
    write(
        BANKS / "ALL_APPROVED_NONBLIND.review.json",
        {
            "scope": "SELF_EVALUATION",
            "bank_fingerprint": digest(ubank),
            "materials_authorized": True,
            "hidden_materials_excluded": True,
            "reviews": [
                {"reviewer": a.approver, "role": "A", "approved_at": now, "decision": "APPROVED"}
            ],
        },
    )
    catalog.append(
        {
            "id": "ALL_APPROVED_NONBLIND",
            "label": "승인 문항 종합(개발용 전체)",
            "set": "union",
            "blind": False,
            "registered": len(union_rows),
            "in_engine_bank": len(union_rows),
            "excluded_by_engine": 0,
            "excluded_reasons": {},
            "dropped_duplicates": len(dropped),
            "lab_categories": dict(Counter(r["lab_category"] for r in union_rows)),
            "difficulty": dict(Counter(r["difficulty"] for r in union_rows)),
            "bank": "ALL_APPROVED_NONBLIND.bank.json",
            "review": "ALL_APPROVED_NONBLIND.review.json",
            "authority": "GOLD_AUTHORITY_A_ONLY.json",
            "registry": "ALL_APPROVED_NONBLIND.registry.json",
            "location": "repo banks/",
            "bank_sha256": sha(BANKS / "ALL_APPROVED_NONBLIND.bank.json"),
            "approval": "구성 은행들의 승인(A 전달)을 합친 은행",
            "independent_evidence": "구성 은행별 증빙 수준 참조",
        }
    )
    # duplicate / similar report across all banks (incl. blind): ids, identical questions, near-identical (char 3-gram Jaccard >= 0.8)
    allitems = []
    for bid, _lab, rows, _reg, blind, _skey, _srcs, _indep in plan:
        for r in rows:
            allitems.append((bid, blind, r["item"]["qid"], r["item"]["question"]))

    def grams(t):
        t = re.sub(r"\s+", "", t.lower())
        return {t[i : i + 3] for i in range(max(1, len(t) - 2))}

    G = [grams(x[3]) for x in allitems]
    idc = Counter(x[2] for x in allitems)
    exact, near = [], []
    for i in range(len(allitems)):
        for j in range(i + 1, len(allitems)):
            if allitems[i][0] == allitems[j][0]:
                continue
            if re.sub(r"\s+", "", allitems[i][3]) == re.sub(r"\s+", "", allitems[j][3]):
                exact.append([allitems[i][:3], allitems[j][:3]])
            else:
                inter = len(G[i] & G[j])
                if inter / max(1, len(G[i] | G[j])) >= 0.8:
                    near.append([allitems[i][:3], allitems[j][:3]])
    report = {
        "total_registered": len(allitems),
        "id_collisions_across_banks": {k: v for k, v in idc.items() if v > 1},
        "identical_questions_across_banks": exact,
        "near_identical_pairs_jaccard_ge_0_8": near,
        "note": "독립 시험지 원본은 중복이 있어도 삭제하지 않음. 중복 제거는 전체 승인 문항 혼합 출제에서만 적용. 블라인드와 개발용 간 중복은 blind_vs_dev 로 별도 표시",
        "blind_vs_dev": [p for p in exact + near if any(x[1] for x in p) != all(x[1] for x in p)],
    }
    write(BANKS / "BANK_DUPLICATE_REPORT.json", report)
    write(
        BANKS / "APPROVAL_PROVENANCE.json",
        {
            "note": "A 의 승인 전달과 독립 검수 증빙을 구분해 기록. B/C 승인 댓글·시각을 생성하지 않음.",
            "entries": prov,
        },
    )
    write(
        BANKS / "BANK_CATALOG.json",
        {
            "schema": "bank-catalog-1",
            "generated_at": now,
            "sources": [
                {"file": k, "sha256": v, "verified_against_expected": True}
                for k, v in hashes.items()
            ],
            "set_description_sheet": desc,
            "banks": catalog,
        },
    )
    print(
        json.dumps(
            {
                "registered": registered,
                "total": sum(registered.values()),
                "excluded": {c["id"]: c["excluded_by_engine"] for c in catalog},
                "exact_dups": len(exact),
                "near_dups": len(near),
                "id_collisions": len(report["id_collisions_across_banks"]),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
