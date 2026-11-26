"""Stage 1 시범 5문항 선정 (규칙 기반·결정적, 근거 기록). 대표 유형: 각주 / 복합 / 절차 / 일반 사양 / 정상 거부.
선정 기준은 '문항 유형 + AF 조립이 해당 기술을 실제로 발동하는지'(질문 문장·검색 결과만 사용)이며 정답·점수는 쓰지 않는다. 독립 홀드아웃이 아니라 DEV40 안의 연결·안전 점검용이다.
사용: python -m af_ultimate.stage1_select <출력 json>"""

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path[:0] = [str(REPO / "src"), str(REPO), str(WORK / "tools")]
from af_ultimate.assembler import Assembler
from af_ultimate.relidx import RelIndex

ACC = {"F08", "F09", "F10", "F11", "F12", "F13"}


def main(out):
    import af_generation_eval as AF

    rows = AF.get_eval("dev40")
    dev = {r["qid"]: r for r in rows}
    cap = json.load(open(WORK / "af_ultimate/capture/capture_AF-07d.json", encoding="utf-8"))
    byq = {}
    for q in cap["rows"]:
        byq.setdefault(q["qid"], q)
    rel = RelIndex(WORK, REPO)
    info = {}
    for qid, r in dev.items():
        q = byq.get(qid)
        if q is None:
            continue
        base = [rel.ev[i] for i in q["context"] if i in rel.ev]
        cands = [rel.ev[i] for i in q["ranked"] if i in rel.ev and i not in set(q["context"])]
        res = {
            p: Assembler(rel, ACC, p).assemble(q["question"], q["models"], base, cands)
            for p in ("accuracy", "balanced")
        }
        added = [a["origin"] for a in res["accuracy"].log["added"]]
        kinds = [u.id.rsplit(":", 1)[1][:2] for u in res["accuracy"].units]
        info[qid] = {
            "category": r["category"],
            "answerable": str(r["answerable"]),
            "models": len(q["models"]),
            "n91": kinds.count("91"),
            "n92": kinds.count("92"),
            "n94_95": kinds.count("94") + kinds.count("95"),
            "base_units": len(base),
            "acc_units": len(res["accuracy"].units),
            "bal_units": len(res["balanced"].units),
            "added": sorted(set(added)),
        }
    pick = {}
    cand = lambda f: sorted((qid for qid in info if f(info[qid])), key=lambda x: x)  # noqa: E731
    fn = sorted(cand(lambda i: i["n91"] > 0), key=lambda x: (-info[x]["n91"], x))
    pick["footnote"] = fn[0] if fn else None
    cp = sorted(
        cand(lambda i: i["category"] == "compound" and i["models"] >= 1),
        key=lambda x: (-(info[x]["n92"] + info[x]["n91"]), -info[x]["base_units"], x),
    )
    pick["compound"] = next((x for x in cp if x != pick["footnote"]), None)
    pr = sorted(
        cand(lambda i: i["category"] == "howto" and i["n94_95"] > 0),
        key=lambda x: (-info[x]["n94_95"], x),
    )
    pick["procedure"] = next((x for x in pr if x not in pick.values()), None)
    gs = sorted(
        cand(lambda i: i["category"] == "spec" and i["n91"] == 0 and i["answerable"] == "True"),
        key=lambda x: (-(info[x]["base_units"] - info[x]["bal_units"]), x),
    )
    pick["general_spec"] = next((x for x in gs if x not in pick.values()), None)
    nr = sorted(
        cand(lambda i: i["answerable"] == "False"),
        key=lambda x: (-(info[x]["base_units"] - info[x]["bal_units"]), x),
    )
    # 정상 거부 문항은 캡처(오프라인 검색 재현)에 없는 경우가 많아, 있으면 압축량이 큰 문항, 없으면 DEV40 의 answerable=False 문항 중 qid 가 가장 앞선 것
    pick["normal_refusal"] = (
        nr[0]
        if nr
        else next(iter(sorted(q for q, r in dev.items() if str(r["answerable"]) == "False")), None)
    )
    why = {
        "footnote": "ACCURACY 조립에서 검증된 각주 본문 근거 전용 단위(F08)가 가장 많이 추가되는 문항 — 인용 앵커 치환·쪽 보존 실측용",
        "compound": "유형 compound 중 표 제목·각주·관계 단위가 가장 많이 추가되는 문항(F09 포함 가능) — 항목별 답변·모델 혼입 점검",
        "procedure": "유형 howto 중 이전/다음 단계 단위(F11)가 가장 많이 추가되는 문항 — 절차 누락 점검",
        "general_spec": "각주 없는 일반 사양 문항 중 BALANCED 에서 컨텍스트가 가장 많이 줄어드는 문항 — F12 압축 안전성(정답 유지) 점검",
        "normal_refusal": "answerable=False 문항 중 BALANCED 압축이 가장 큰 문항 — 정상 거부 유지·잘못된 답변 점검(선정에만 answerable 필드를 사용, 생성 입력에는 쓰지 않음)",
    }
    res = {
        "selected": {
            k: {
                "qid": v,
                "why": why[k],
                "profile": info.get(v, "오프라인 캡처 없음(검색 재현 불가) — 프로필 없음"),
            }
            for k, v in pick.items()
        },
        "qids": [v for v in pick.values() if v],
        "caveat": "DEV40 내 선정(독립 홀드아웃 아님). 연결·안전 점검용이며 일반화 근거로 쓰지 않는다.",
        "dev40_with_capture": len(info),
    }
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1])

# ruff: noqa: E402  (sys.path 설정 뒤 import — 하니스/스크립트 구조상 의도)
