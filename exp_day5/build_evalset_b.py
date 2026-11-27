"""Day-5 보류(held-out) 개발 평가셋 MAX30B (14문항) 생성·원문 대조.

    python -m exp_day5.build_evalset_b --raw-brochure <브로슈어 PDF 폴더> --raw-manual <설명서 PDF 폴더> --out .cache/suff/max30b.jsonl

목적: MAX30 에서 실패를 보고 만든 개선 기법을 **보지 않은 문항**으로 검증한다. 개선 기법 설계·구현이 끝나기 전에, 모델 출력을 보지 않고
브로슈어 원문에서 읽어 작성했다(MAX30 이 쓰지 않은 속성 위주). 모든 key_fact 는 해당 쪽 원문 문자열과 자동 대조한다(의미 검증 아님).
gold_status='DRAFT_A_HELDOUT' — 사람 교차 검수 전. 비공개 문항·blind58·MAX15·MAX15B 는 보지 않았다.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .build_evalset import BI, BL, L2, MI, ML, T7, T8, T9, ev, q, verify

ITEMS = [
    q(
        "B-01",
        "1.브로슈어 단일 사양",
        "compound",
        "DCP-T830DW의 스캔 해상도는 광학 기준과 ADF 사용 시 각각 얼마인가요?",
        [T8],
        True,
        "광학 최대 1,200 x 2,400 dpi, ADF 사용 시 최대 1,200 x 600 dpi입니다.",
        ["광학 최대 1,200 x 2,400 dpi", "ADF 최대 1,200 x 600 dpi"],
        ev((BI, 7)),
        [(BI, 7, "광학:최대1,200x2,400dpi(ADF:최대1,200x600dpi)")],
    ),
    q(
        "B-02",
        "1.브로슈어 단일 사양",
        "spec",
        "MFC-L2805DW의 스캔 속도는 A4 기준 흑백과 컬러가 각각 얼마인가요?",
        [L2],
        True,
        "A4 기준 흑백 22.5 ipm, 컬러 7.5 ipm입니다.",
        ["흑백 22.5 ipm", "컬러 7.5 ipm"],
        ev((BL, 5)),
        [(BL, 5, "[A4]22.5/7.5ipm")],
    ),
    q(
        "B-03",
        "3.측정 기준·조건부 수치",
        "compound",
        "MFC-L2805DW의 팩스 전송 속도와 메모리 전송 가능 페이지 수는 얼마이고, 어떤 조건으로 측정한 값인가요?",
        [L2],
        True,
        "전송 속도는 약 2.5초, 메모리 전송은 최대 400페이지이며 둘 다 ITU-T 테스트 차트, 표준 해상도, JBIG 조건입니다.",
        ["약 2.5초", "최대 400페이지", "ITU-T 테스트 차트, 표준 해상도, JBIG"],
        ev((BL, 5)),
        [
            (BL, 5, "약2.5초(ITU-T테스트차트,표준해상도,JBIG)"),
            (BL, 5, "최대400페이지(ITU-T테스트차트,표준해상도,JBIG)"),
        ],
    ),
    q(
        "B-04",
        "8.모델별 차이 구분",
        "disambiguation",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 Scan To 기능에 USB 메모리가 포함된 모델은?",
        [T7, T8, T9],
        True,
        "MFC-T930DW만 USB 메모리가 포함됩니다. DCP-T730DW와 DCP-T830DW는 이미지, OCR, 이메일, 파일입니다.",
        [
            "MFC-T930DW만 USB 메모리 포함",
            "DCP-T730DW 이미지, OCR, 이메일, 파일",
            "DCP-T830DW 이미지, OCR, 이메일, 파일",
        ],
        ev((BI, 6), (BI, 7)),
        [(BI, 7, "이미지,OCR,이메일,파일,USB메모리"), (BI, 6, "이미지,OCR,이메일,파일")],
    ),
    q(
        "B-05",
        "5.AND 조건 판정",
        "disambiguation",
        "세 잉크젯 모델(DCP-T730DW, DCP-T830DW, MFC-T930DW)의 인쇄 해상도는 서로 같은가요?",
        [T7, T8, T9],
        True,
        "같습니다. 세 모델 모두 최대 1,200 x 6,000 dpi입니다.",
        ["세 모델 모두 최대 1,200 x 6,000 dpi"],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "최대1,200x6,000dpi"), (BI, 7, "최대1,200x6,000dpi")],
    ),
    q(
        "B-06",
        "10.각주·예외",
        "compound",
        "DCP-T830DW의 관리 도구는 무엇이고, 그 항목에 붙은 각주는 어떤 내용인가요?",
        [T8],
        True,
        "관리 도구는 BRAdmin Light, EWS이며 각주 (x)는 Mac과 Linux에서는 미지원이고 support.brother.com에서 다운로드 가능하다는 내용입니다.",
        ["BRAdmin Light, EWS", "Mac과 Linux에서는 미지원", "support.brother.com에서 다운로드 가능"],
        ev((BI, 7), (BI, 6)),
        [(BI, 7, "BRAdminLight(x),EWS"), (BI, 6, "Mac과Linux에서는미지원")],
    ),
    q(
        "B-07",
        "6.OR 조건 판정",
        "compound",
        "MFC-L2805DW의 PC 팩스에서 송신과 수신에 각각 지원하는 운영체제는?",
        [L2],
        True,
        "수신은 Windows 전용이고 송신은 Windows와 Linux(LPR/CUPS)를 지원합니다.",
        ["수신 Windows 전용", "송신 Windows, Linux"],
        ev((BL, 5)),
        [(BL, 5, "수신:Windows전용"), (BL, 5, "송신:Windows,Linux")],
    ),
    q(
        "B-08",
        "1.브로슈어 단일 사양",
        "compound",
        "MFC-L2805DW의 표준 용지함과 수동 급지대에 사용할 수 있는 용지 무게 범위는 각각 얼마인가요?",
        [L2],
        True,
        "표준 용지함은 60 - 163 g/㎡, 수동 급지대는 60 - 230 g/㎡입니다.",
        ["표준 용지함 60 - 163 g/㎡", "수동 급지대 60 - 230 g/㎡"],
        ev((BL, 5)),
        [(BL, 5, "60-163g/㎡/60-230g/㎡")],
    ),
    q(
        "B-09",
        "1.브로슈어 단일 사양",
        "spec",
        "DCP-T830DW에서 사용할 수 있는 N in 1 복사 방식은 무엇인가요?",
        [T8],
        True,
        "2-in-1, 2-in-1(ID), 4-in-1을 지원합니다.",
        ["2-in-1", "2-in-1(ID)", "4-in-1"],
        ev((BI, 7)),
        [(BI, 7, "2-in-1/2-in-1(ID)/4-in-1")],
    ),
    q(
        "B-10",
        "2.모델별 다중 사양",
        "compound",
        "DCP-T730DW와 MFC-T930DW의 복사 해상도와 확대/축소 비율이 같은가요?",
        [T7, T9],
        True,
        "같습니다. 두 모델 모두 복사 해상도 1,200 x 2,400 dpi, 확대/축소 비율 25% - 400%(1% 단위 조정)입니다.",
        ["복사 해상도 1,200 x 2,400 dpi", "확대/축소 25% - 400%(1% 단위 조정)"],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "1,200x2,400dpi"), (BI, 7, "25%-400%(1%단위조정)")],
    ),
    q(
        "B-11",
        "4.최대·최소 비교",
        "compound",
        "MFC-L2805DW의 표준 용지함과 수동 급지대 중 용량이 더 큰 쪽은 어디이고 각각 몇 매인가요?",
        [L2],
        True,
        "표준 용지함이 더 크며 250매, 수동 급지대는 1매입니다.",
        ["표준 용지함 250매", "수동 급지대 1매"],
        ev((BL, 5)),
        [(BL, 5, "표준용지함250매수동급지대1매")],
    ),
    q(
        "B-12",
        "14.브로슈어 사양 + 매뉴얼 절차",
        "spec",
        "DCP-T830DW의 인쇄 소음은 몇 dB(A)인가요? 브로슈어에 있나요?",
        [T8],
        True,
        "브로슈어 사양표에는 소음 수치가 없고, 사용자 설명서 부록에 인쇄 57.0 dB(A)(대략)로 나와 있습니다.",
        ["브로슈어에 소음 수치 없음", "설명서 인쇄 57.0 dB(A)"],
        ev((MI, 458)),
        [(MI, 458, "57.0dB(A)(대략)")],
    ),
    q(
        "B-13",
        "13.브로슈어·설명서 출처 구분",
        "compound",
        "MFC-L2805DW의 표준 용지함 용량과 사용 가능 용지 무게를 브로슈어와 사용자 설명서에서 확인하면 같은가요?",
        [L2],
        True,
        "같습니다. 표준 용지함 250매이고 용지 무게는 브로슈어·설명서 모두 60 - 163 g/㎡(표준 용지함)입니다.",
        ["표준 용지함 250매", "용지 무게 60 - 163 g/㎡"],
        ev((BL, 5), (ML, 625)),
        [
            (BL, 5, "표준용지함250매"),
            (ML, 625, "250매"),
            (BL, 5, "60-163g/㎡"),
            (ML, 625, "60-163"),
        ],
    ),
    q(
        "B-14",
        "7.부분 답변",
        "compound",
        "DCP-T730DW가 Scan To 로 USB 메모리를 지원하는지 알려주세요.",
        [T7],
        True,
        "브로슈어 6쪽 DCP-T730DW 열의 Scan To 는 이미지, OCR, 이메일, 파일이며 USB 메모리는 기재되어 있지 않습니다(MFC-T930DW 에만 USB 메모리 기재).",
        ["DCP-T730DW Scan To 이미지, OCR, 이메일, 파일", "USB 메모리 미기재"],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "이미지,OCR,이메일,파일"), (BI, 7, "USB메모리")],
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
