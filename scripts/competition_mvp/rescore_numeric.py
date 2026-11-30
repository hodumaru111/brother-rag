"""Free re-scoring of STORED responses. Strict numeric/unit/range matcher; anything uncertain -> REVIEW_REQUIRED.
Does not touch shared modules or original scores."""

import json
import re
import sqlite3
import sys
import unicodedata

NEG = ("않", "없", "불가", "아니", "못", "제외", "미지원", "지원하지")
SEP = r"\s*(?:–|—|~|∼|〜|-|에서|부터)\s*"


def nfkc(s):
    s = unicodedata.normalize("NFKC", s).lower()
    s = s.replace("㎡", "m2").replace("²", "2").replace("㎜", "mm").replace("㎏", "kg")
    return s


def tidy(s):
    s = nfkc(s)
    s = re.sub(r"(\d)\s*(?:–|—|~|∼|〜|-)\s*(\d)", r"\1-\2", s)
    s = re.sub(r"(\d(?:\.\d+)?)\s*(?:에서|부터)\s*(\d)", r"\1-\2", s)
    s = re.sub(r"(\d)\s+(g/m2|mm|매|kg|ppm|ipm|인치|w|dpi|mb|gb|cm)\b", r"\1\2", s)
    s = re.sub(r"(\d)\s+(매|장|인치)", r"\1\2", s)
    s = s.replace(" ", "")
    return s


def required(gold):
    """Values after ':' ; range 'a-b unit' and qualifier numbers inside parentheses are required; label-only parentheses optional."""
    val = gold.split(":", 1)[-1]
    req = []
    for part in re.findall(r"\(([^)]*)\)", val):
        if re.search(r"\d", part):
            req.append(tidy(part.replace("용지", "").strip()))
    main = re.sub(r"\([^)]*\)", "", val)
    t = tidy(main)
    m = re.search(r"\d[\d.,]*(?:-\d[\d.,]*)?(?:g/m2|mm|매|kg|ppm|ipm|인치|w|dpi|mb|gb|cm)", t)
    if not m:
        return None
    req.insert(0, m.group(0))
    return req


def nums(s):
    return re.findall(r"\d+(?:\.\d+)?", s)


MODEL = re.compile(r"(?:dcp|mfc|hl)-[a-z]*\d+[a-z]*")


def rescore(answer, golds, models=None):
    if any(w in answer for w in NEG):
        return "REVIEW_REQUIRED", "negation"
    ans = tidy(answer)
    ok = []
    seen = set(MODEL.findall(ans))
    if models is not None and seen - {nfkc(m) for m in models}:
        return "REVIEW_REQUIRED", "other_model_mentioned"
    ans = MODEL.sub("", ans)
    allowed = set()
    for g in golds:
        req = required(g)
        if req is None:
            return "REVIEW_REQUIRED", "non_numeric_fact"
        for r in req:
            allowed.update(nums(r))
        ok.append(all(r in ans for r in req))
    if not all(ok):
        return "NOT_MATCHED", "required_value_missing_or_different"
    extra = [n for n in nums(ans) if n not in allowed]
    if extra:
        return "REVIEW_REQUIRED", "extra_numbers:" + ",".join(extra[:4])
    return "MATCH_NUMERIC_STRICT", "ok"


def selftest():
    G = ["ADF 지원 문서 무게 범위: 60–105 g/m² (ADF에 넣는 문서)"]
    cases = [
        ("60 에서 105 g/m²입니다", G, "MATCH_NUMERIC_STRICT"),
        ("60~105 g/m²", G, "MATCH_NUMERIC_STRICT"),
        ("50에서 105 g/m²입니다", G, "NOT_MATCHED"),
        ("60에서 105 mm입니다", G, "NOT_MATCHED"),
        ("105에서 60 g/m²", G, "NOT_MATCHED"),
        ("60-105 g/m²를 지원하지 않습니다", G, "REVIEW_REQUIRED"),
        ("60-105 g/m²이고 최대 50매", G, "REVIEW_REQUIRED"),
        (
            "최대 50매입니다(표준 80 g/m² 용지 기준)",
            ["ADF 최대 문서 적재 매수: 50 매 (표준 80 g/m² 용지)"],
            "MATCH_NUMERIC_STRICT",
        ),
        ("최대 50매입니다", ["ADF 최대 문서 적재 매수: 50 매 (표준 80 g/m² 용지)"], "NOT_MATCHED"),
        (
            "최대 50매입니다(표준 64 g/m² 용지)",
            ["ADF 최대 문서 적재 매수: 50 매 (표준 80 g/m² 용지)"],
            "NOT_MATCHED",
        ),
        (
            "147.3에서 355.6 mm",
            ["ADF 지원 문서 길이 범위: 147.3–355.6 mm (ADF에 넣는 문서)"],
            "MATCH_NUMERIC_STRICT",
        ),
        (
            "147.3에서 356.6 mm",
            ["ADF 지원 문서 길이 범위: 147.3–355.6 mm (ADF에 넣는 문서)"],
            "NOT_MATCHED",
        ),
    ]
    cases.append(("MFC-L2805DW의 ADF는 60-105 g/m²입니다", G, "REVIEW_REQUIRED"))
    bad = [
        (a, e, rescore(a, g, ["MFC-L2885DW"])[0])
        for a, g, e in cases
        if rescore(a, g, ["MFC-L2885DW"])[0] != e
    ]
    print("selftest", "PASS" if not bad else bad, len(cases))
    return not bad


if __name__ == "__main__":
    # Free re-scoring of stored results.sqlite: rescore_numeric.py <run_dir> [--out <new json path>]   (run_dir is opened read-only, never modified)
    assert selftest()
    argv = sys.argv[1:]
    out_path = argv[argv.index("--out") + 1] if "--out" in argv else None
    runs = [a for a in argv if a != "--out" and a != out_path]
    out = {}
    for run in runs:
        c = sqlite3.connect("file:" + run.replace("\\", "/") + "/results.sqlite?mode=ro", uri=True)
        for _k, p in c.execute("select key,payload from results order by key"):
            d = json.loads(p)
            v, why = rescore(
                d["response"]["answer"], d["item"]["key_facts"], d["item"]["target_models"]
            )
            out.setdefault(run, {})[d["qid"]] = {
                "original_answer_proxy": d["score"]["answer_proxy"],
                "numeric_rescore": v,
                "reason": why,
            }
            print(d["qid"], d["score"]["answer_proxy"], "->", v, why)
    if out_path:
        json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
