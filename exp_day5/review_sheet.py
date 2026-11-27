"""평가셋 교차 검수 시트 생성 (B/C 가 원문 PDF 와 대조하며 채우는 체크리스트).

    python -m exp_day5.review_sheet --facts .cache/day5/build/facts.jsonl --out docs/DAY5_EVALSET_REVIEW_SHEET.md

원문 쪽 본문·청크는 싣지 않는다. 문항·정답·근거 쪽·사실 ID(셀 위치)·확인 포인트만 싣는다.
자동 문자열 대조(build_evalset 이 이미 수행)는 '값이 해당 쪽 텍스트에 있다'만 보장한다. 모델·열 귀속, 측정 조건,
각주 적용 범위, 정답 문장의 완전성은 사람이 원문(렌더링)을 보고 확인해야 한다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .build_evalset import BI, BL, ITEMS, compact

NAMES = {BI: "BRO-INKJET-T830", BL: "BRO-LASER-L2805"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--facts", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    facts = [
        json.loads(ln) for ln in a.facts.read_text(encoding="utf-8").splitlines() if ln.strip()
    ]
    out = [
        "# Day-5 MAXIMUM30 평가셋 교차 검수 시트",
        "",
        "상태: **검수 대기** (모든 문항 `gold_status=DRAFT_A`, 작성자 A 1인) · 대상 파일 `eval/day5_dev_v3.jsonl` (30문항)",
        "",
        "## 검수 규칙",
        "",
        "1. 원문 PDF(BRO-INKJET-T830 8쪽, BRO-LASER-L2805 6쪽, 기존 설명서)를 **렌더링 이미지로** 보며 대조한다. 텍스트 추출 결과만 보지 않는다.",
        "2. 자동 문자열 대조는 '값이 그 쪽 텍스트에 있다'만 확인했다. 열(모델) 귀속·측정 조건·각주·정답 문장의 빠진 값은 **사람이 확인**한다.",
        "3. 고칠 때는 **원문 근거**를 먼저 적는다. 현재 모델의 답변에 맞춰 gold 를 바꾸지 않는다. 변경은 아래 '변경 기록'에 남긴다.",
        "4. 근거 쪽은 PDF 실제 쪽(1부터)이다. 레이저 브로슈어는 인쇄 번호가 PDF 쪽 +1 이다(PDF 5쪽 = 인쇄 `6`).",
        "5. 판정: `OK`(그대로) / `FIX`(정답·근거 수정 필요, 사유 기재) / `DROP`(문항 부적합) / `?`(보류). 검수자 이니셜을 적는다.",
        "6. 기존 blind58·MAX15·MAX15B 와 공식 비공개 문항은 이 검수에 쓰지 않는다.",
        "",
        "## 문항별 확인표",
        "",
    ]
    for it in ITEMS:
        out += [f"### {it['qid']} · {it['max_type']}", "", f"- 질문: {it['question']}"]
        out.append(
            f"- 대상 모델: {', '.join(it['target_models']) or '(없음)'} · 답변 가능: {'예' if it['answerable'] else '아니오(근거 없음 문항)'}"
        )
        out.append(f"- 정답(gold): {it['gold_answer']}")
        if it["key_facts"]:
            out.append("- key_facts: " + " / ".join(f"`{k}`" for k in it["key_facts"]))
        ev = ", ".join(
            f"{NAMES.get(g['document_id'], g['document_id'])} {g['page']}쪽"
            for g in it["gold_evidence"]
        )
        out.append(f"- 근거 쪽: {ev or '(없음)'}")
        auto = []
        for doc, page, sub in it["checks"]:
            ids = sorted(
                {
                    f["fact_id"]
                    for f in facts
                    if f["document_id"] == doc
                    and f["pdf_page"] == page
                    and f["model"] in it["target_models"]
                    and compact(sub).strip("()") in compact(f["value_raw"])
                }
            )
            auto.append(
                f"`{sub}` → {NAMES.get(doc, doc)} {page}쪽"
                + (f" (사실 {', '.join(ids)})" if ids else "")
            )
        if auto:
            out.append("- 자동 대조 통과(의미 검증 아님): " + "; ".join(auto))
        for key, label in (
            ("conditions", "측정 조건·각주"),
            ("confusables", "혼동하기 쉬운 값(다른 열·문서)"),
            ("wrong_criteria", "오답 기준"),
        ):
            if it.get(key):
                out.append(f"- {label}: " + " · ".join(it[key]))
        out += [
            "",
            "| 모델·열 귀속 | 측정 조건·각주 | PDF 쪽 | 정답 완전성 | 오답 기준 | 판정 | 검수자 | 메모 |",
            "|---|---|---|---|---|---|---|---|",
            "| ☐ | ☐ | ☐ | ☐ | ☐ |  |  |  |",
            "",
        ]
    out += [
        "## 변경 기록",
        "",
        "| 일시 | qid | 변경 전 | 변경 후 | 원문 근거(문서·쪽) | 검수자 |",
        "|---|---|---|---|---|---|",
        "|  |  |  |  |  |  |",
        "",
    ]
    a.out.write_text("\n".join(out), encoding="utf-8")
    print(f"{len(ITEMS)}문항 시트 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
