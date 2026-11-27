"""Day-5 결정론 추론 보류 평가셋 MAX30C (8문항) 생성·원문 대조.

    python -m exp_day5.build_evalset_c --raw-brochure <브로슈어 PDF 폴더> --raw-manual <설명서 PDF 폴더> --out .cache/suff/max30c.jsonl

결정론 엔진(brag.reason.engine)을 **실행해 보기 전에** 지원 유형(모델 조건 판정·3상태 조회·같은가/더 큰가 비교)별로 작성했고,
엔진 출력을 보고 문항·정답을 고치지 않았다. 정답은 브로슈어 원문 쪽에서 읽었고 key_fact 는 해당 쪽 원문과 자동 대조한다(의미 검증 아님).
gold_status='DRAFT_A_HELDOUT' — 사람 교차 검수 전.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .build_evalset import BI, BL, L2, T7, T8, T9, ev, q, verify

ITEMS = [
    q(
        "C-01",
        "8.모델별 차이 구분",
        "disambiguation",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 스피드 다이얼과 그룹 다이얼이 모두 기재된 모델은?",
        [T7, T8, T9],
        True,
        "MFC-T930DW만 기재되어 있습니다(스피드 다이얼 40, 그룹 다이얼 최대 6개 그룹). DCP-T830DW는 '-' 표기, DCP-T730DW는 해당 항목이 기재되어 있지 않습니다.",
        [
            "MFC-T930DW 스피드 다이얼 40, 그룹 다이얼 최대 6개 그룹",
            "DCP-T830DW '-' 표기",
            "DCP-T730DW 미기재",
        ],
        ev((BI, 7)),
        [(BI, 7, "최대6개그룹"), (BI, 7, "스피드다이얼")],
    ),
    q(
        "C-02",
        "5.AND 조건 판정",
        "disambiguation",
        "세 잉크젯 모델(DCP-T730DW, DCP-T830DW, MFC-T930DW)의 최대 스캔 크기와 최대 복사 크기는 서로 같은가요?",
        [T7, T8, T9],
        True,
        "같습니다. 세 모델 모두 최대 스캔 크기와 최대 복사 크기가 최대 A4/LTR입니다.",
        ["세 모델 모두 최대 스캔 크기 최대 A4/LTR", "세 모델 모두 최대 복사 크기 최대 A4/LTR"],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "최대스캔크기"), (BI, 7, "최대복사크기"), (BI, 7, "최대A4/LTR")],
    ),
    q(
        "C-03",
        "9.수치 비교",
        "compound",
        "MFC-L2805DW의 표준 용지함과 출력 용지함 중 용량이 더 큰 쪽은 어디이고, 각각 몇 매인가요?",
        [L2],
        True,
        "표준 용지함이 250매로 출력 용지함 120매보다 큽니다.",
        ["표준 용지함 250매", "출력 용지함 120매", "표준 용지함이 더 큼"],
        ev((BL, 5)),
        [(BL, 5, "250매"), (BL, 5, "120매")],
    ),
    q(
        "C-04",
        "8.모델별 차이 구분",
        "compound",
        "DCP-T830DW와 MFC-T930DW의 그룹 다이얼은 각각 어떻게 되나요?",
        [T8, T9],
        True,
        "MFC-T930DW는 최대 6개 그룹이고, DCP-T830DW는 표에 '-' 로만 표기되어 있습니다.",
        ["MFC-T930DW 최대 6개 그룹", "DCP-T830DW '-' 표기"],
        ev((BI, 7)),
        [(BI, 7, "최대6개그룹"), (BI, 7, "그룹다이얼")],
    ),
    q(
        "C-05",
        "6.OR 조건 판정",
        "disambiguation",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW, MFC-L2805DW 중 Mopria 를 지원하는 모델은?",
        [T7, T8, T9, L2],
        True,
        "네 모델 모두 모바일 솔루션에 Mopria 가 포함되어 있습니다.",
        ["네 모델 모두 Mopria 포함"],
        ev((BI, 6), (BI, 7), (BL, 5)),
        [(BI, 6, "Mopria"), (BI, 7, "Mopria"), (BL, 5, "Mopria")],
    ),
    q(
        "C-06",
        "3.측정 기준·조건부 수치",
        "compound",
        "세 잉크젯 모델(DCP-T730DW, DCP-T830DW, MFC-T930DW)의 첫 장 인쇄 시간(FPOT)은 각각 얼마인가요?",
        [T7, T8, T9],
        True,
        "DCP-T730DW는 최대 6.2초(흑백)·6.5초(컬러), DCP-T830DW와 MFC-T930DW는 최대 6.0초(흑백)·6.5초(컬러)입니다.",
        [
            "DCP-T730DW 최대 6.2초(흑백) 6.5초(컬러)",
            "DCP-T830DW 최대 6.0초(흑백) 6.5초(컬러)",
            "MFC-T930DW 최대 6.0초(흑백) 6.5초(컬러)",
        ],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "최대6.2초(흑백)및6.5초(컬러)"), (BI, 7, "최대6.0초(흑백)및6.5초(컬러)")],
    ),
    q(
        "C-07",
        "6.OR 조건 판정",
        "disambiguation",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 스피드 다이얼을 사용할 수 있다고 확인되는 모델은?",
        [T7, T8, T9],
        True,
        "MFC-T930DW(40)만 확인됩니다. DCP-T830DW는 '-' 표기이고 DCP-T730DW는 항목이 기재되어 있지 않습니다.",
        ["MFC-T930DW 스피드 다이얼 40", "DCP-T830DW '-' 표기", "DCP-T730DW 미기재"],
        ev((BI, 7)),
        [(BI, 7, "스피드다이얼")],
    ),
    q(
        "C-08",
        "7.측정 기준 비교",
        "compound",
        "MFC-L2805DW와 MFC-T930DW 중 복사 속도 수치가 더 큰 모델은 어디인가요?",
        [L2, T9],
        True,
        "단위와 측정 기준이 달라 직접 비교할 수 없습니다. MFC-L2805DW는 최대 34/36 cpm, MFC-T930DW는 ESAT/sESAT 기준 최대 13.0 ipm(흑백)입니다.",
        [
            "MFC-L2805DW 최대 34/36 cpm",
            "MFC-T930DW 최대 13.0 ipm(흑백)",
            "단위·측정 기준이 달라 직접 비교 불가",
        ],
        ev((BL, 5), (BI, 7)),
        [(BL, 5, "최대34/36cpm"), (BI, 7, "최대13.0ipm(흑백)")],
    ),
]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--raw-brochure", type=Path, required=True)
    ap.add_argument("--raw-manual", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    problems = verify(ITEMS, a.raw_brochure, a.raw_manual)
    for p in problems:
        print("FAIL", p)
    if problems:
        return 1
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w", encoding="utf-8", newline="\n") as f:
        for it in ITEMS:
            row = {k: v for k, v in it.items() if k != "checks"}
            row["gold_status"] = "DRAFT_A_HELDOUT"
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"문항 {len(ITEMS)}개, 원문 대조 통과 → {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
