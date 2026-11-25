"""근거 전용 단위 325개의 인용 내용이 실제 PDF 원문(쪽)과 일치하는지 대조 (D0 청크가 아니라 PDF 를 PyMuPDF 로 직접 읽음, API 0).
기호 복원(AF-05) 줄은 PDF 추출 글자와 다를 수 있어 '엄격 일치'와 '영숫자·한글만 비교(기호 무시)'를 나눠 센다. 사용: python -m af_ultimate.unit_pdf_check <pdf 폴더> <출력 json>"""

import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO)]
import pymupdf

from af_ultimate.citation_contract import all_units
from af_ultimate.relidx import RelIndex
from af_ultimate.text import nlines

strict = lambda s: re.sub(r"\s+", "", s)  # noqa: E731
loose = lambda s: re.sub(r"[^0-9A-Za-z가-힣]", "", s)  # noqa: E731
hangul = lambda s: re.sub(r"[^0-9가-힣]", "", s)  # noqa: E731  (AF-05 기호 복원 줄: PDF 는 a/b 글자, 단위는 ▲/▼)


def main(pdf_dir, out):
    man = {
        d["document_id"]: d["file_name"]
        for d in json.loads((REPO / "data/manifest.json").read_text(encoding="utf-8"))["documents"]
    }
    rel = RelIndex(WORK, REPO)
    units = all_units(rel)
    docs, cache = {}, {}
    res = {
        "units": len(units),
        "lines": 0,
        "strict_ok": 0,
        "loose_ok": 0,
        "units_all_strict": 0,
        "units_all_loose": 0,
        "units_with_missing": [],
        "by_kind": {},
    }
    for cid, u in units.items():
        key = (u.document_id, u.page_start)
        if key not in cache:
            doc = docs.setdefault(u.document_id, pymupdf.open(Path(pdf_dir) / man[u.document_id]))
            cache[key] = doc[u.page_start - 1].get_text()
        pt = cache[key]
        ps, pl, ph = strict(pt), loose(pt), hangul(pt)
        ls = [ln for ln in nlines(u.text) if loose(ln)]
        s_ok = sum(strict(ln) in ps for ln in ls)
        l_ok = sum(loose(ln) in pl for ln in ls)
        h_ok = sum(hangul(ln) in ph for ln in ls if hangul(ln))
        h_n = sum(1 for ln in ls if hangul(ln))
        res["lines"] += len(ls)
        res["strict_ok"] += s_ok
        res["loose_ok"] += l_ok
        res["hangul_digit_lines_ok"] = res.get("hangul_digit_lines_ok", 0) + h_ok
        res["hangul_digit_lines"] = res.get("hangul_digit_lines", 0) + h_n
        res["units_all_hangul_digit"] = res.get("units_all_hangul_digit", 0) + (h_ok == h_n)
        res["units_all_strict"] += s_ok == len(ls)
        res["units_all_loose"] += l_ok == len(ls)
        k = res["by_kind"].setdefault(cid.rsplit(":", 1)[1][:2], {"units": 0, "all_loose": 0})
        k["units"] += 1
        k["all_loose"] += l_ok == len(ls)
        if h_ok < h_n:
            res["units_with_missing"].append(
                {
                    "id": cid,
                    "missing": [ln[:40] for ln in ls if hangul(ln) and hangul(ln) not in ph][:2],
                }
            )
    res["units_with_missing"] = res["units_with_missing"][:10]
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(
        json.dumps({k: v for k, v in res.items() if k != "units_with_missing"}, ensure_ascii=False),
        len(res["units_with_missing"]),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
