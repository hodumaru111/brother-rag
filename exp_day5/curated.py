"""브로슈어 비표(非表) 쪽의 모델 귀속 사실 (제품 소개 글머리·홍보 문구).

사양표가 아닌 쪽에서도 '어느 모델의 어떤 특징'인지 쪽 구조로 분명한 문구만 사실로 만든다.
- 잉크젯 4쪽: 제품 블록(모델명 + 글머리)을 열 기하(모델명 글자 중심 ↔ 글머리 줄 중심)로 귀속한다. 손으로 매핑하지 않는다.
- 그 밖(표지 문구, 레이저 2·4쪽): 아래 QUOTES 의 인용문이 해당 쪽 원문에 실제로 있는지(공백 무시) 검증한 것만 쓴다.
- 쪽 구조상 모델이 특정되지 않는 문구(잉크젯 3·5쪽 시리즈 소개 등)는 사실로 만들지 않는다(원문 쪽 청크로만 남는다).
- 홍보 문구는 value_status='promotional' 로 표시해 사양표 값과 구분한다.
"""

from __future__ import annotations

import re
from pathlib import Path

import pymupdf

from brag.models import in_scope_codes

from .facts import DOCS

MODEL_LINE = re.compile(r"^(?:DCP|MFC|HL)-[A-Z]?\d{3,4}[A-Z]*$")


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s)


def page_lines(page) -> list[dict]:
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            t = "".join(s["text"] for s in ln["spans"]).strip()
            if t:
                x0, y0, x1, y1 = ln["bbox"]
                out.append(
                    {
                        "text": t,
                        "x0": x0,
                        "x1": x1,
                        "y0": y0,
                        "cx": (x0 + x1) / 2,
                        "size": ln["spans"][0]["size"],
                    }
                )
    return out


def product_bullets(page) -> dict[str, list[str]]:
    """제품 블록: 모델명 줄(큰 글자) 아래 글머리 줄을 열 중심이 가장 가까운 모델에 귀속."""
    lines = page_lines(page)
    heads = [ln for ln in lines if MODEL_LINE.match(ln["text"])]
    bullet_x = {round(ln["x0"]) for ln in lines if ln["text"] == "•"}
    out: dict[str, list[str]] = {h["text"]: [] for h in heads}
    if not heads:
        return out
    ytop = min(h["y0"] for h in heads)
    for ln in sorted(lines, key=lambda ln_: (ln_["y0"], ln_["x0"])):
        if ln["text"] == "•" or ln["y0"] <= ytop + 1 or MODEL_LINE.match(ln["text"]):
            continue
        if not any(0 < ln["x0"] - bx <= 30 for bx in bullet_x):  # 글머리 오른쪽에 붙은 줄만
            continue
        head = min(heads, key=lambda h: abs(h["cx"] - ln["cx"]))
        out[head["text"]].append(re.sub(r"\s+", " ", ln["text"]))
    return out


# (document_id, 쪽) → [(모델, 항목, 인용문들, 각주 표식)]  인용문은 쪽 원문에 모두 있어야 한다.
QUOTES: dict[str, list[dict]] = {
    "bro_inkjet_t830": [
        {
            "page": 1,
            "model": "DCP-T730DW",
            "attr": "표지 문구: 최대 인쇄 매수(잉크 세트)",
            "quotes": ["7,500매#", "5,000매#", "DCP-T730DW"],
            "value": "최대 인쇄 매수 흑백 7,500매#, 컬러 5,000매#",
            "marks": ["#"],
            "basis": "표지 제품 사진 표기(DCP-T730DW)",
        },
    ],
    "bro_laser_l2805": [
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "빠른 인쇄 속도 (홍보 문구)",
            "quotes": ["최대34ppm**의속도와빠른예열로", "첫장을8.5초내로출력"],
            "value": "최대 34ppm**의 속도와 빠른 예열로 첫 장을 8.5초 내로 출력하여 작업 효율이 뛰어납니다.",
            "marks": ["**"],
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "자동 양면 인쇄 용지 절감 (홍보 문구)",
            "quotes": ["자동양면인쇄*로용지사용량을", "최대50%까지줄일수있습니다"],
            "value": "자동 양면 인쇄*로 용지 사용량을 최대 50%까지 줄일 수 있습니다.",
            "marks": ["*"],
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "N-in-1 인쇄 (홍보 문구)",
            "quotes": ["N-in-1인쇄를통해", "한면당최대4페이지까지출력할수있습니다"],
            "value": "N-in-1 인쇄를 통해 모든 용지를 최대한 활용하여 한 면당 최대 4페이지까지 출력할 수 있습니다.",
            "marks": [],
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "저소음 모드 (홍보 문구)",
            "quotes": ["저소음모드로소음과에너지소비를", "줄일수있습니다"],
            "value": "저소음 모드로 소음과 에너지 소비를 줄일 수 있습니다.",
            "marks": [],
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "간편한 연결 (홍보 문구)",
            "quotes": ["간편한연결**", "듀얼밴드무선랜(2.4GHz,5GHz)을지원하여", "Wi-FiDirect"],
            "value": "모바일 프린팅, Wi-Fi Direct와 같은 편리한 기능으로 간편하고 원활하게 작업할 수 있습니다. 듀얼밴드 무선랜(2.4GHz, 5GHz)을 지원하여 빠른 속도를 제공합니다.",
            "marks": ["**"],
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "제품 구성 아이콘 설명",
            "quotes": [
                "2.4/5.0GHz",
                "Wi-FiDirect",
                "50매자동문서급지대",
                "자동양면인쇄",
                "(A4전용)",
                "모바일및클라우드",
                "250매용지함",
                "최대34ppm",
                "(A4기준)",
                "한글지원",
                "LCD디스플레이",
            ],
            "value": "2.4/5.0GHz 무선 랜 및 Wi-Fi Direct / 50매 자동 문서 급지대 / 자동 양면 인쇄 (A4 전용) / 모바일 및 클라우드 인쇄 기능 / 250매 용지함 / 최대 34ppm (A4 기준) / 한글 지원 LCD 디스플레이",
            "marks": [],
            "basis": "4쪽 제품 사진(MFC-L2805DW 표기)의 아이콘 설명",
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "모바일 연결: Brother Mobile Connect App",
            "quotes": [
                "BrotherMobileConnectApp",
                "인쇄와스캔을실행할수있고",
                "토너잔량을확인할수있습니다",
            ],
            "value": "어디서나 모바일 기기를 통해 인쇄와 스캔을 실행할 수 있고 토너 잔량을 확인할 수 있습니다.",
            "marks": [],
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "모바일 연결: AirPrint",
            "quotes": ["AirPrint", "AirPrint지원기기*에서", "무선인쇄가가능합니다"],
            "value": "프린터와 동일한 네트워크 세그먼트에 연결된 AirPrint 지원 기기*에서 무선 인쇄가 가능합니다. Mac, iPhone, iPad와 호환 가능합니다.",
            "marks": ["*"],
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "모바일 연결: Mopria Print",
            "quotes": ["Mopria", "Android™기기에서직접무선인쇄를실행할수있습니다"],
            "value": "프린터와 동일한 네트워크 세그먼트에 연결된 지원 가능한 모든 Android™ 기기에서 직접 무선 인쇄를 실행할 수 있습니다.",
            "marks": [],
        },
    ],
}
# 같은 쪽에 적힌 각주 정의(쪽 하단·본문 별표). 값은 쪽 원문에서 확인한 문장이다.
PAGE_MARKS: dict[tuple[str, int], dict[str, str]] = {
    ("bro_laser_l2805", 2): {"*": "A4 전용", "**": "일부 기능은 일부 모델에 한함."},
    ("bro_laser_l2805", 4): {"*": "동일 네트워크 연결 시"},
}


def build_curated_facts(
    pdf: Path, doc_id: str, legend: dict[str, tuple[str, int]]
) -> tuple[list[dict], list[str]]:
    cfg = DOCS[doc_id]
    problems: list[str] = []
    facts: list[dict] = []
    with pymupdf.open(pdf) as d:
        texts = {i + 1: compact(d[i].get_text("text")) for i in range(len(d))}
        n = 0
        for q in QUOTES.get(doc_id, []):
            pg = q["page"]
            miss = [s for s in q["quotes"] if compact(s) not in texts[pg]]
            if miss:
                problems.append(f"{doc_id} p{pg} 인용문이 원문에 없음: {miss}")
                continue
            marks = {}
            for m in q["marks"]:
                if m in PAGE_MARKS.get((doc_id, pg), {}):
                    marks[m] = (PAGE_MARKS[(doc_id, pg)][m], pg)
                elif m in legend:
                    marks[m] = legend[m]
                else:
                    problems.append(f"{doc_id} p{pg} 각주 표식 {m} 정의를 찾지 못함")
            n += 1
            facts.append(
                _fact(
                    doc_id,
                    cfg,
                    pg,
                    f"c{n:02d}",
                    q["model"],
                    q["attr"],
                    q["value"],
                    marks,
                    "manual_quote_verified",
                    q.get("basis"),
                )
            )
        if doc_id == "bro_inkjet_t830":
            blocks = product_bullets(d[3])
            for name, bullets in blocks.items():
                codes = in_scope_codes(name)
                if not codes or not bullets:
                    continue
                n += 1
                facts.append(
                    _fact(
                        doc_id,
                        cfg,
                        4,
                        f"c{n:02d}",
                        codes[0],
                        "제품 소개 글머리 (4쪽 제품 블록)",
                        " / ".join(bullets),
                        {},
                        "geometry_bullets",
                        "4쪽 제품 블록(모델명 아래 글머리)",
                    )
                )
    return facts, problems


def _fact(doc_id, cfg, page, rid, model, attr, value, marks, method, basis):
    return {
        "fact_id": f"{doc_id}:p{page:02d}:x:{rid}:{model}",
        "document_id": doc_id,
        "response_document_id": cfg["response_id"],
        "pdf_page": page,
        "table_id": None,
        "row_id": rid,
        "column_id": None,
        "model": model,
        "section": None,
        "attribute_raw": attr,
        "attribute_normalized": compact(attr),
        "value_raw": value,
        "value_lines": [value],
        "value_status": "promotional",
        "value_normalized": None,
        "unit": [],
        "qualifier": sorted(set(re.findall(r"최대|약|미만|이상|이하", value))),
        "measurement_standard": [],
        "measurement_mode": [],
        "paper_size": [],
        "condition": [],
        "footnote_ids": list(marks),
        "footnote_texts": {k: v[0] for k, v in marks.items()},
        "footnote_source_pages": sorted({v[1] for v in marks.values()}),
        "footnote_unresolved": [],
        "applicability": {
            "type": "page_structure",
            "basis": basis,
            "covers_columns": [],
            "other_models_in_cell": [],
        },
        "source_bbox": None,
        "source_chunk_ids": [],
        "extraction_method": method,
        "verification_status": "auto_grid" if method == "geometry_bullets" else "quote_verified",
    }
