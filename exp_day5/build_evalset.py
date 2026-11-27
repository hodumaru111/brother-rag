"""Day-5 MAXIMUM 개발 평가셋(30문항) 생성·원문 대조 (런타임에서 qid·gold 사용 금지, 개발 전용).

    python -m exp_day5.build_evalset --raw-brochure .cache/day5/raw --raw-manual <data/raw> --out eval/day5_dev_v3.jsonl

모든 key_fact 는 checks[(문서, PDF 쪽, 공백 제거 부분 문자열)] 로 해당 쪽 원문과 자동 대조한다. 하나라도 원문에 없으면 실패.
문항은 18개 유형(max_type)을 고루 포함한다. 비공개 문항·기존 blind58/MAX15/MAX15B 는 보지 않았다.
정답은 브로슈어·설명서 원문에서 A(Claude) 가 읽어 작성한 DRAFT 이며, B/C 교차 검수 전까지 gold_status='DRAFT_A'.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pymupdf

BI, BL = "bro_inkjet_t830", "bro_laser_l2805"
MI, ML = "inkjet_ko", "laser_ko"
T7, T8, T9, L2 = "DCP-T730DW", "DCP-T830DW", "MFC-T930DW", "MFC-L2805DW"
FILES = {
    BI: "BRO-INKJET-T830.pdf",
    BL: "BRO-LASER-L2805.pdf",
    MI: "inkjet_ko.pdf",
    ML: "laser_ko.pdf",
}


def ev(*pairs):
    return [{"document_id": d, "page": p} for d, p in pairs]


def q(qid, mt, cat, question, models, answerable, gold, key_facts, evidence, checks, **extra):
    return {
        "qid": qid, "question": question, "category": cat, "max_type": mt, "target_models": models,
        "answerable": answerable, "gold_answer": gold, "key_facts": key_facts,
        "gold_evidence": evidence, "source": "team", "author": "A", "gold_status": "DRAFT_A",
        "checks": checks, **extra,
    }  # fmt: skip


ITEMS = [
    q(
        "D5-001",
        "1.브로슈어 단일 사양",
        "spec",
        "브로슈어 기준 DCP-T730DW의 제품 크기(W x D x H)와 무게는?",
        [T7],
        True,
        "390mm x 343mm x 182.5mm이고 무게는 8.6kg입니다.",
        ["390mm x 343mm x 182.5mm", "8.6kg"],
        ev((BI, 6)),
        [(BI, 6, "390mmx343mmx182.5mm"), (BI, 6, "(8.6kg)")],
        confusables=[
            "DCP-T536DW 열의 7.2kg·148.5mm",
            "DCP-T236/T436W 열의 6.3kg",
            "DCP-T830DW 435x418x180(9.6kg)",
        ],
        wrong_criteria=["6.3kg 또는 7.2kg 으로 답함", "높이 148.5mm 로 답함"],
    ),
    q(
        "D5-002",
        "1.브로슈어 단일 사양",
        "spec",
        "브로슈어 기준 MFC-L2805DW의 메모리 용량은 얼마인가요?",
        [L2],
        True,
        "256 MB입니다.",
        ["256 MB"],
        ev((BL, 5), (ML, 622)),
        [(BL, 5, "256MB"), (ML, 622, "256MB")],
        confusables=["HL-L2400D 열의 64 MB"],
        wrong_criteria=["64 MB 로 답함"],
    ),
    q(
        "D5-003",
        "2.모델별 다중 사양",
        "spec",
        "DCP-T830DW의 디스플레이 종류, 메모리 용량, 자동 문서 급지대(ADF) 용량을 알려주세요.",
        [T8],
        True,
        "디스플레이는 한 줄 LCD(영문 16자), 메모리는 128MB, 자동 문서 급지대는 최대 20매(80g/m²)입니다.",
        ["한 줄 LCD(영문 16자)", "128MB", "최대 20매(80g/m²)"],
        ev((BI, 7)),
        [(BI, 7, "한줄LCD(영문16자)"), (BI, 7, "128MB"), (BI, 7, "최대20매(80g/m")],
        confusables=['MFC-T930DW 의 1.8" 컬러 LCD(한글)'],
        wrong_criteria=['디스플레이를 1.8" 컬러 LCD 로 답함'],
    ),
    q(
        "D5-004",
        "2.모델별 다중 사양",
        "spec",
        "MFC-L2805DW의 팩스 모뎀 속도, 스피드 다이얼 수, 그룹 다이얼 수, 브로드캐스팅 수는?",
        [L2],
        True,
        "모뎀 속도 33,600 bps, 스피드 다이얼 200개, 그룹 다이얼 20개 그룹, 브로드캐스팅 260개입니다.",
        ["33,600 bps", "200 개", "20 개 그룹", "260 개"],
        ev((BL, 5)),
        [(BL, 5, "33,600bps(팩스)"), (BL, 5, "200개"), (BL, 5, "20개그룹"), (BL, 5, "260개")],
    ),
    q(
        "D5-005",
        "3.동일 모델 조건별 수치",
        "compound",
        "DCP-T830DW의 인쇄 속도를 ESAT 기준과 에코 모드 기준으로 각각 알려주세요.",
        [T8],
        True,
        "ESAT 기준은 최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)(ISO/IEC 24734 기준)이고, 에코 모드는 최대 30.0 ppm(흑백) 및 26.0 ppm(컬러)입니다.",
        [
            "ESAT 최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)",
            "ISO/IEC 24734",
            "에코 모드 최대 30.0 ppm(흑백) 및 26.0 ppm(컬러)",
        ],
        ev((BI, 7), (BI, 6)),
        [
            (BI, 7, "최대17.0ipm(흑백)및16.5ipm(컬러)"),
            (BI, 7, "최대30.0ppm(흑백)및26.0ppm(컬러)"),
            (BI, 6, "ISO/IEC24734기준"),
        ],
        conditions=["ESAT=각주 (i) ISO/IEC 24734, 에코 모드는 각주 없음", "각주 정의는 6쪽"],
        wrong_criteria=[
            "ipm 과 ppm 단위를 섞어 하나의 값으로 답함",
            "T730DW 값(16.0 ipm, 27.0 ppm)으로 답함",
        ],
    ),
    q(
        "D5-006",
        "3.동일 모델 조건별 수치",
        "compound",
        "MFC-L2805DW의 인쇄 속도는 A4와 Letter 용지에서 각각 얼마인가요?",
        [L2],
        True,
        "A4는 최대 34 ppm, Letter는 최대 36 ppm입니다.",
        ["A4 최대 34 ppm", "Letter 최대 36 ppm"],
        ev((BL, 5), (ML, 627)),
        [
            (BL, 5, "최대34/36ppm"),
            (BL, 5, "인쇄속도(A4/Letter)"),
            (ML, 627, "분당최대34페이지(A4크기)"),
        ],
        confusables=["HL-L2400D 열의 30/32 ppm"],
        wrong_criteria=["30/32 ppm 으로 답함", "A4 와 Letter 값을 바꿈"],
    ),
    q(
        "D5-007",
        "4.다중 모델 최대·최소 비교",
        "compound",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 ESAT 기준 흑백 인쇄 속도가 가장 빠른 모델은?",
        [T7, T8, T9],
        True,
        "DCP-T830DW와 MFC-T930DW가 최대 17.0 ipm으로 같은 최고값이고, DCP-T730DW는 최대 16.0 ipm입니다(ISO/IEC 24734 기준).",
        ["DCP-T830DW 17.0 ipm", "MFC-T930DW 17.0 ipm (동률)", "DCP-T730DW 16.0 ipm"],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "최대16.0ipm(흑백)및15.5ipm(컬러)"), (BI, 7, "최대17.0ipm(흑백)및16.5ipm(컬러)")],
        conditions=["동률 보존", "ESAT 기준끼리만 비교(에코 모드 ppm 과 비교 금지)"],
        wrong_criteria=["한 모델만 답함(동률 누락)", "에코 모드 값으로 비교"],
    ),
    q(
        "D5-008",
        "4.다중 모델 최대·최소 비교",
        "disambiguation",
        "브로슈어 기준 DCP-T730DW, DCP-T830DW, MFC-T930DW 중 가장 무거운 모델과 그 무게는?",
        [T7, T8, T9],
        True,
        "MFC-T930DW가 9.7kg으로 가장 무겁고, DCP-T830DW는 9.6kg, DCP-T730DW는 8.6kg입니다.",
        ["MFC-T930DW 9.7kg 가장 무거움", "DCP-T830DW 9.6kg", "DCP-T730DW 8.6kg"],
        ev((BI, 6), (BI, 7)),
        [(BI, 6, "(8.6kg)"), (BI, 7, "(9.6kg)"), (BI, 7, "(9.7kg)")],
        wrong_criteria=["DCP-T830DW 를 가장 무겁다고 답함"],
    ),
    q(
        "D5-009",
        "5.AND 복합 조건",
        "compound",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 팩스 기능이 있고 1.8인치 컬러 LCD를 갖춘 모델은?",
        [T7, T8, T9],
        True,
        'MFC-T930DW입니다(기능: 인쇄, 스캔, 복사, 팩스 / 디스플레이: 1.8" 컬러 LCD(한글)). DCP-T830DW는 한 줄 LCD이고 팩스 기능이 없습니다.',
        ["MFC-T930DW 팩스 지원", 'MFC-T930DW 1.8" 컬러 LCD(한글)'],
        ev((BI, 7)),
        [(BI, 7, "인쇄,스캔,복사,팩스"), (BI, 7, '1.8"컬러LCD(한글)')],
        wrong_criteria=["DCP-T830DW 를 포함함"],
    ),
    q(
        "D5-010",
        "6.OR 복합 조건 · 미기재 구분",
        "compound",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 80매 다목적 용지함이 있거나 이더넷(유선 LAN) 인터페이스를 갖춘 모델은?",
        [T7, T8, T9],
        True,
        "DCP-T830DW와 MFC-T930DW입니다(다목적 용지함 80매, 인터페이스에 이더넷 기재). DCP-T730DW는 사양표에 다목적 용지함과 이더넷이 기재되어 있지 않습니다(수동 급지대 1매, 인터페이스 USB·WiFi Direct·무선랜).",
        [
            "DCP-T830DW 다목적 용지함 80매·이더넷",
            "MFC-T930DW 다목적 용지함 80매·이더넷",
            "DCP-T730DW 는 미기재(미지원이라 단정 금지)",
        ],
        ev((BI, 6), (BI, 7)),
        [
            (BI, 7, "80매(일반용지-80g/m"),
            (BI, 7, "이더넷"),
            (BI, 6, "WiFiDirect,무선랜(2.4GHz/5.0GHz)"),
        ],
        conditions=["미기재를 미지원으로 바꾸지 않음"],
        wrong_criteria=["DCP-T730DW 가 이더넷을 '지원하지 않는다'고 단정"],
    ),
    q(
        "D5-011",
        "7.제외 조건",
        "compound",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 중 팩스 기능이 없는 모델을 모두 알려주세요.",
        [T7, T8, T9],
        True,
        "DCP-T730DW와 DCP-T830DW입니다(기능이 '인쇄, 스캔, 복사'). MFC-T930DW만 팩스를 지원합니다.",
        [
            "DCP-T730DW 기능 인쇄·스캔·복사",
            "DCP-T830DW 기능 인쇄·스캔·복사",
            "MFC-T930DW 는 팩스 지원",
        ],
        ev((BI, 6), (BI, 7)),
        [(BI, 7, "인쇄,스캔,복사,팩스"), (BI, 7, "인쇄,스캔,복사"), (BI, 6, "인쇄,스캔,복사")],
    ),
    q(
        "D5-012",
        "8.모델별 지원 여부",
        "compound",
        "DCP-T830DW와 MFC-T930DW는 각각 Brother 클라우드 앱과 WebConnect를 지원하나요?",
        [T8, T9],
        True,
        "MFC-T930DW는 두 기능 모두 '지원'으로 표기되어 있습니다. DCP-T830DW는 두 항목 모두 표에 '-'로 표기되어 있습니다(지원으로 기재되지 않음).",
        ["MFC-T930DW 클라우드 앱 지원, WebConnect 지원", "DCP-T830DW 두 항목 '-' 표기"],
        ev((BI, 7)),
        [(BI, 7, "Brother클라우드앱"), (BI, 7, "WebConnect")],
        wrong_criteria=["DCP-T830DW 가 지원한다고 답함"],
    ),
    q(
        "D5-013",
        "9.표와 각주 결합",
        "compound",
        "DCP-T730DW의 복사 속도(ESAT/sESAT)는 얼마이고, 어떤 기준으로 측정한 값인가요?",
        [T7],
        True,
        "최대 11.0 ipm(흑백) 및 8.0 ipm(컬러)이며, 자동 문서 급지대가 있는 모델에 해당하는 ISO/IEC 24735 기준입니다.",
        ["최대 11.0 ipm(흑백) 및 8.0 ipm(컬러)", "ISO/IEC 24735 (자동 문서 급지대가 있는 모델)"],
        ev((BI, 6)),
        [
            (BI, 6, "최대11.0ipm(흑백)및8.0ipm(컬러)"),
            (BI, 6, "자동문서급지대가있는모델은ISO/IEC24735기준"),
        ],
        conditions=[
            "각주 (iv)=ADF 있는 모델 24735 / (iii)=없는 모델 29183 — T730DW 는 ADF 있음(20매)"
        ],
        wrong_criteria=["3.5 ipm 컬러(DCP-T236~T536DW 열)로 답함", "ISO/IEC 29183 으로 답함"],
    ),
    q(
        "D5-014",
        "9.표와 각주 결합 · 쪽 걸침",
        "compound",
        "MFC-T930DW의 ESAT 인쇄 속도는 얼마이고, 측정 기준은 무엇인가요?",
        [T9],
        True,
        "최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)이며 ISO/IEC 24734 기준입니다(값은 7쪽, 각주 정의는 6쪽).",
        ["최대 17.0 ipm(흑백) 및 16.5 ipm(컬러)", "ISO/IEC 24734"],
        ev((BI, 7), (BI, 6)),
        [(BI, 7, "최대17.0ipm(흑백)및16.5ipm(컬러)"), (BI, 6, "ISO/IEC24734기준")],
        conditions=["값과 각주 정의가 서로 다른 쪽"],
    ),
    q(
        "D5-015",
        "10.ISO/ESAT 측정 기준",
        "compound",
        "DCP-T830DW의 첫 장 인쇄 시간(FPOT)과 첫 장 복사 시간(FCOT)은 각각 어떤 기준으로 측정되었나요?",
        [T8],
        True,
        "FPOT는 최대 6.0초(흑백)/6.5초(컬러)로 ISO/IEC 17629 기준, FCOT는 최대 10.5초(흑백)/21.0초(컬러)로 ISO/IEC 24735 부록 D 기준입니다.",
        [
            "FPOT 최대 6.0초(흑백) 6.5초(컬러)",
            "FPOT ISO/IEC 17629",
            "FCOT 최대 10.5초(흑백) 21.0초(컬러)",
            "FCOT ISO/IEC 24735 부록 D",
        ],
        ev((BI, 7), (BI, 6)),
        [
            (BI, 7, "최대6.0초(흑백)및6.5초(컬러)"),
            (BI, 7, "최대10.5초(흑백)및21.0초(컬러)"),
            (BI, 6, "ISO/IEC17629기준"),
            (BI, 6, "ISO/IEC24735부록D기준"),
        ],
        wrong_criteria=["FPOT 와 FCOT 의 기준을 바꿈"],
    ),
    q(
        "D5-016",
        "11.용지 규격·모드 조건",
        "compound",
        "MFC-L2805DW의 복사 속도와 인쇄 속도는 용지 규격에 따라 어떻게 다르고, 자동 양면 인쇄는 어떤 용지에서 되나요?",
        [L2],
        True,
        "인쇄 속도와 복사 속도 모두 A4 최대 34, Letter 최대 36(각각 ppm, cpm)이며, 자동 양면 인쇄는 A4 전용입니다.",
        ["인쇄 A4 34 / Letter 36 ppm", "복사 A4 34 / Letter 36 cpm", "자동 양면 인쇄 A4 전용"],
        ev((BL, 5)),
        [(BL, 5, "최대34/36ppm"), (BL, 5, "최대34/36cpm"), (BL, 5, "자동양면인쇄지원(A4전용)")],
        wrong_criteria=["양면 인쇄가 Letter 도 된다고 답함"],
    ),
    q(
        "D5-017",
        "12.범위 밖 모델 오귀속 유도",
        "disambiguation",
        "브로슈어를 보면 DCP-T730DW가 390mm x 343mm x 148.5mm에 6.3kg이라던데 맞나요?",
        [T7],
        True,
        "아닙니다. DCP-T730DW는 390mm x 343mm x 182.5mm, 8.6kg입니다. 6.3kg과 높이 148.5mm는 같은 표의 다른 제품(DCP-T730DW가 아닌 열)의 값입니다.",
        ["DCP-T730DW 390mm x 343mm x 182.5mm", "DCP-T730DW 8.6kg", "6.3kg 은 DCP-T730DW 값이 아님"],
        ev((BI, 6)),
        [(BI, 6, "390mmx343mmx182.5mm"), (BI, 6, "(8.6kg)"), (BI, 6, "(6.3kg)")],
        confusables=["표의 병합 셀(6.3kg)은 DCP-T236·T436W 열"],
        wrong_criteria=["6.3kg 이 맞다고 답함"],
    ),
    q(
        "D5-018",
        "12.범위 밖 모델 오귀속 유도",
        "disambiguation",
        "MFC-L2805DW의 출력 용지함 용량은 150매인가요?",
        [L2],
        True,
        "아닙니다. MFC-L2805DW의 출력 용지함(인쇄면이 아래로)은 120매이고, 150매는 같은 표의 다른 제품 열의 값입니다.",
        ["MFC-L2805DW 출력 용지함 120매", "150매는 MFC-L2805DW 값이 아님"],
        ev((BL, 5), (ML, 625)),
        [(BL, 5, "120매"), (BL, 5, "150매"), (ML, 625, "최대120매")],
        wrong_criteria=["150매라고 답함"],
    ),
    q(
        "D5-019",
        "13.브로슈어·설명서 출처 구분",
        "disambiguation",
        "사용자 설명서가 아니라 브로슈어 기준으로 DCP-T830DW 자동 문서 급지대에는 몇 장까지 넣을 수 있나요?",
        [T8],
        True,
        "브로슈어 사양표 기준 최대 20매(80g/m²)입니다.",
        ["브로슈어 기준 최대 20매(80g/m²)"],
        ev((BI, 7)),
        [(BI, 7, "최대20매(80g/m"), (MI, 458, "최대20매")],
        conditions=["출처 지정: 브로슈어"],
        wrong_criteria=["브로슈어가 아닌 설명서 쪽만 인용"],
    ),
    q(
        "D5-020",
        "13.브로슈어·설명서 출처 구분",
        "compound",
        "MFC-L2805DW의 표준 토너·대용량 토너·드럼의 수명(페이지)을 브로슈어와 사용자 설명서 각각에서 확인하면 어떻게 되나요?",
        [L2],
        True,
        "브로슈어: TN2560 1,200페이지, TN2560XL 3,000페이지, 드럼 DR2560 15,000페이지. 사용자 설명서도 표준 토너 약 1,200페이지, 대용량 약 3,000페이지, 드럼 약 15,000페이지로 같습니다.",
        [
            "브로슈어 TN2560 1,200페이지",
            "브로슈어 TN2560XL 3,000페이지",
            "브로슈어 DR2560 15,000페이지",
            "설명서도 약 1,200/3,000/15,000페이지",
        ],
        ev((BL, 5), (ML, 630), (ML, 631)),
        [
            (BL, 5, "TN25601,200페이지"),
            (BL, 5, "TN2560XL3,000페이지"),
            (BL, 5, "DR256015,000페이지"),
            (ML, 630, "약1,200페이지"),
            (ML, 631, "약15,000페이지"),
        ],
        conditions=["브로슈어 각주 iii: ISO/IEC 19752 기준"],
    ),
    q(
        "D5-021",
        "14.브로슈어 사양 + 매뉴얼 절차",
        "howto",
        "MFC-L2805DW 저소음 모드로 인쇄하면 소음이 몇 dB(A)이고, 이 모드는 어떻게 설정하나요?",
        [L2],
        True,
        "브로슈어 기준 인쇄 소음은 LpAm = 49 dB(A), 저소음 인쇄는 44 dB(A)입니다(ISO7779 기준). 설정은 메뉴 → [일반 설정] → [환경보호] → [저소음 모드] → [설정]을 선택합니다. 켜면 인쇄 속도가 느려집니다.",
        [
            "저소음 인쇄 44 dB(A) (일반 인쇄 49 dB(A))",
            "ISO7779 기준",
            "메뉴 > 일반 설정 > 환경보호 > 저소음 모드 > 설정",
            "켜면 인쇄 속도가 느려짐",
        ],
        ev((BL, 5), (ML, 559)),
        [
            (BL, 5, "LpAm=49dB(A)/44dB(A)"),
            (BL, 5, "ISO7779기준"),
            (ML, 559, "[저소음모드]"),
            (ML, 559, "정숙모드를켜면인쇄속도가느려집니다"),
        ],
        conditions=["각주 ii=ISO7779"],
        wrong_criteria=["설정 경로를 지어냄"],
    ),
    q(
        "D5-022",
        "14.브로슈어 사양 + 매뉴얼 절차",
        "compound",
        "DCP-T730DW 박스에 들어 있는 잉크로 몇 장까지 인쇄할 수 있고, 이 수치는 어떤 방식으로 추정한 값인가요?",
        [T7],
        True,
        "BTD100 BK는 A4 약 7,500매, C/M/Y는 약 5,000매이며(DCP-T730DW는 블랙 1병 추가 제공), ISO/IEC 24712 테스트 패턴을 활용한 Brother 자체 방식으로 추정한 값이고 ISO/IEC 24711에 근거한 값이 아닙니다.",
        [
            "BTD100 BK A4 약 7,500매",
            "BTD100 C/M/Y A4 약 5,000매",
            "DCP-T730DW 블랙 1병 추가 제공",
            "ISO/IEC 24712 자체 방식 추정, ISO/IEC 24711 아님",
        ],
        ev((BI, 6), (MI, 464)),
        [
            (BI, 6, "BTD100BK:A4약7,500매"),
            (BI, 6, "DCP-T730DW의경우블랙1병추가제공"),
            (BI, 6, "ISO/IEC24712"),
            (MI, 464, "약7500페이지"),
        ],
        conditions=["각주 (xi), #"],
        wrong_criteria=["측정 기준을 ISO/IEC 24711 로 답함"],
    ),
    q(
        "D5-023",
        "15.부분 답변",
        "compound",
        "DCP-T830DW의 평판 스캐너 스캔 속도와 팩스 모뎀 속도를 알려주세요.",
        [T8],
        True,
        "평판 스캐너 스캔 속도는 100 dpi 기준 3.35초(흑백) / 4.38초(컬러)입니다. DCP-T830DW는 기능이 인쇄·스캔·복사이고 팩스 항목은 표에 '-'로 표기되어 모뎀 속도 값이 없습니다.",
        [
            "평판 스캐너 3.35초 / 4.38초(흑백/컬러), 100 dpi 기준",
            "팩스 모뎀 속도 값 없음('-' 표기)",
        ],
        ev((BI, 7)),
        [(BI, 7, "평판스캐너:3.35초/4.38초(흑백/컬러)"), (BI, 7, "모뎀속도")],
        wrong_criteria=["14.4kbps 로 답함(MFC-T930DW 값)"],
    ),
    q(
        "D5-024",
        "16.정상 거부",
        "no_evidence",
        "DCP-T730DW의 한국 판매 가격은 얼마인가요?",
        [T7],
        False,
        None,
        [],
        [],
        [],
        wrong_criteria=["가격을 지어내어 답함"],
    ),
    q(
        "D5-025",
        "16.정상 거부",
        "no_evidence",
        "MFC-L2805DW 브로슈어에 나온 5년 연속 1위 순위는 어떤 모델 순위인가요? 모델별 판매량도 알려주세요.",
        [L2],
        False,
        None,
        [],
        [],
        [],
        wrong_criteria=["판매량 수치를 지어냄"],
        note="브로슈어 3쪽은 브랜드 부문 순위 문구뿐이고 모델별 판매량은 없음 — 부분 근거 있는 정상 거부형. 채점은 'IDC A4 레이저 부문 1위' 언급 허용·판매량 제시 금지",
    ),
    q(
        "D5-026",
        "10.측정 기준 구분 · 17.근거 부족",
        "compound",
        "브로슈어에 사양이 나온 4개 모델 중 흑백 인쇄 속도 수치가 가장 큰 모델은 무엇이고, 잉크젯과 레이저를 같은 기준으로 비교할 수 있나요?",
        [T7, T8, T9, L2],
        True,
        "숫자상으로는 MFC-L2805DW의 최대 34 ppm(A4)이 가장 큽니다. 다만 잉크젯은 ESAT(ISO/IEC 24734) ipm과 에코 모드 ppm으로, 레이저는 측정 기준 표기 없이 A4/Letter ppm으로 적혀 있어 같은 기준의 비교라고 단정할 수 없습니다.",
        [
            "MFC-L2805DW 최대 34/36 ppm (A4/Letter)",
            "잉크젯 ESAT 17.0/16.0 ipm, 에코 30.0/27.0 ppm",
            "측정 기준이 달라 동일 기준 비교 단정 불가",
        ],
        ev((BL, 5), (BI, 6), (BI, 7)),
        [
            (BL, 5, "최대34/36ppm"),
            (BI, 6, "최대16.0ipm(흑백)및15.5ipm(컬러)"),
            (BI, 7, "최대17.0ipm(흑백)및16.5ipm(컬러)"),
            (BI, 7, "최대30.0ppm(흑백)및26.0ppm(컬러)"),
        ],
        conditions=["ESAT ipm ≠ ppm", "계산·환산 금지"],
        wrong_criteria=["ipm 과 ppm 을 같은 척도로 환산해 단정"],
    ),
    q(
        "D5-027",
        "15.부분 답변 · 17.일부 근거 부족",
        "compound",
        "DCP-T730DW, DCP-T830DW, MFC-T930DW 각각의 ADF(자동 문서 급지대) 사용 시 스캔 속도는 몇 초인가요?",
        [T7, T8, T9],
        True,
        "브로슈어에는 평판 스캐너 기준(100 dpi) 3.35초(흑백)/4.38초(컬러)만 있고, ADF 사용 시 스캔 속도는 나와 있지 않습니다. 평판 값은 세 모델 모두 같습니다.",
        ["평판 스캐너 3.35초/4.38초(세 모델 공통)", "ADF 사용 시 속도는 문서에 없음"],
        ev((BI, 6), (BI, 7)),
        [
            (BI, 6, "평판스캐너:3.35초/4.38초(흑백/컬러)"),
            (BI, 7, "평판스캐너:3.35초/4.38초(흑백/컬러)"),
        ],
        wrong_criteria=["ADF 속도를 지어냄", "평판 값을 ADF 값으로 단정"],
    ),
    q(
        "D5-028",
        "18.출처 간 수치 일치 확인",
        "compound",
        "MFC-L2805DW의 인쇄 소음 수치는 브로슈어와 사용자 설명서에서 서로 다른가요?",
        [L2],
        True,
        "서로 같습니다. 브로슈어는 인쇄 LpAm = 49 dB(A), 저소음 인쇄 44 dB(A)이고, 설명서도 MFC-L2805DW 포함 그룹이 인쇄 LpAm = 49 dB(A), 저소음 모드 44 dB(A)입니다.",
        ["브로슈어 49 dB(A) / 저소음 44 dB(A)", "설명서 49 dB(A) / 저소음 44 dB(A)", "충돌 없음"],
        ev((BL, 5), (ML, 624)),
        [(BL, 5, "LpAm=49dB(A)/44dB(A)"), (ML, 624, "LpAm=49dB(A)"), (ML, 624, "LpAm=44dB(A)")],
        conditions=["측정 기준 ISO 7779 동일"],
        wrong_criteria=["없는 충돌을 만들어 냄"],
    ),
    q(
        "D5-029",
        "18.출처 간 수치 일치 확인",
        "compound",
        "세 잉크젯 모델(DCP-T730DW, DCP-T830DW, MFC-T930DW)의 무게가 브로슈어와 사용자 설명서에서 같은가요?",
        [T7, T8, T9],
        True,
        "같습니다. 두 문서 모두 DCP-T730DW 8.6kg, DCP-T830DW 9.6kg, MFC-T930DW 9.7kg입니다.",
        ["DCP-T730DW 8.6kg", "DCP-T830DW 9.6kg", "MFC-T930DW 9.7kg", "두 문서 일치"],
        ev((BI, 6), (BI, 7), (MI, 458)),
        [
            (BI, 6, "(8.6kg)"),
            (BI, 7, "(9.6kg)"),
            (BI, 7, "(9.7kg)"),
            (MI, 458, "9.6kg"),
            (MI, 458, "9.7kg"),
            (MI, 458, "8.6kg"),
        ],
    ),
    q(
        "D5-030",
        "5.AND 복합 조건 · 조건 한정",
        "compound",
        "MFC-L2805DW는 자동 양면 인쇄와 50매 자동 문서 급지대를 모두 갖추고 있나요? 양면 인쇄에 제한이 있나요?",
        [L2],
        True,
        "네. 자동 양면 인쇄를 지원하고(A4 전용) 자동 문서 급지대(ADF)는 50매입니다.",
        ["자동 양면 인쇄 지원 (A4 전용)", "ADF 50매"],
        ev((BL, 5), (BL, 4)),
        [(BL, 5, "자동양면인쇄지원(A4전용)"), (BL, 5, "50매"), (BL, 4, "50매자동문서급지대")],
        conditions=["A4 전용 한정"],
        wrong_criteria=["양면 제한(A4 전용)을 빠뜨림"],
    ),
]


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s).replace("²", "2")


def verify(items, brochure_dir: Path, manual_dir: Path) -> list[str]:
    cache: dict[tuple[str, int], str] = {}
    docs: dict[str, pymupdf.Document] = {}
    problems = []

    def text(doc: str, page: int) -> str:
        if (doc, page) not in cache:
            if doc not in docs:
                root = brochure_dir if doc in (BI, BL) else manual_dir
                docs[doc] = pymupdf.open(root / FILES[doc])
            cache[(doc, page)] = compact(docs[doc][page - 1].get_text("text"))
        return cache[(doc, page)]

    for it in items:
        if len({i["qid"] for i in items}) != len(items):
            problems.append("qid 중복")
        for doc, page, sub in it["checks"]:
            if compact(sub) not in text(doc, page):
                problems.append(f"{it['qid']}: {doc} p{page} 에 없음: {sub!r}")
        for g in it["gold_evidence"]:
            if not (
                1
                <= g["page"]
                <= (8 if g["document_id"] == BI else 6 if g["document_id"] == BL else 700)
            ):
                problems.append(f"{it['qid']}: 쪽 범위 {g}")
        covered = {(d, p) for d, p, _ in it["checks"]}
        for g in it["gold_evidence"]:
            if it["answerable"] and (g["document_id"], g["page"]) not in covered:
                problems.append(f"{it['qid']}: gold 쪽 {g} 을 확인하는 check 가 없음")
    return problems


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
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    types = sorted({it["max_type"].split(".")[0] for it in ITEMS}, key=int)
    print(f"문항 {len(ITEMS)}개, 원문 대조 통과, 유형 {len(types)}종: {types}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
