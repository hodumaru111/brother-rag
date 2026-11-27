"""브로슈어 비표(非表) 쪽의 모델 귀속 사실 (제품 소개 글머리·홍보 문구).

사양표가 아닌 쪽에서도 '어느 모델의 어떤 특징'인지 쪽 구조로 분명한 문구만 사실로 만든다.
- 잉크젯 4쪽: 제품 블록(모델명 + 글머리)을 열 기하(모델명 글자 중심 ↔ 글머리 줄 중심)로 귀속한다. 손으로 매핑하지 않는다.
- 그 밖(표지 문구, 레이저 2·4쪽): 아래 QUOTES 의 앵커(쪽·줄 좌표·텍스트 해시)가 PDF 와 맞는 것만 쓰고, 값은 그 줄에서 추출한다(원문 문구를 코드에 두지 않는다).
- 쪽 구조상 모델이 특정되지 않는 문구(잉크젯 3·5쪽 시리즈 소개 등)는 사실로 만들지 않는다(원문 쪽 청크로만 남는다).
- 홍보 문구는 value_status='promotional' 로 표시해 사양표 값과 구분한다.
"""

from __future__ import annotations

import hashlib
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


# 원문 문구는 코드에 두지 않는다(팀 규칙: 원문·청크 본문 미커밋). 대신 PDF 쪽·줄 좌표(bbox)와 줄 텍스트의 해시를 둔다.
# 빌드 때 같은 좌표의 줄 텍스트를 PDF 에서 추출해 해시가 맞아야 쓰고, 값은 그 추출 텍스트로 만든다(원문 그대로, 공백만 정규화).
#   segments[i]: lines=줄 bbox 목록(쪽 안에서 좌표가 같은 줄 1개씩, 허용 오차 LINE_TOL), sha=줄들을 공백으로 이은 텍스트의 compact SHA-256 앞 16자,
#                use=값에 쓰는가(False 면 검증 전용). fmt=구분자 문자열(값 = 구분자.join(사용 구간)) 또는 '{0}' 자리표시자 템플릿.
#   value_sha: 최종 값의 SHA-256 앞 16자(재현성 확인: 값이 바뀌면 청크 SHA 가 바뀐다).
QUOTES: dict[str, list[dict]] = {
    "bro_inkjet_t830": [
        {
            "page": 1,
            "model": "DCP-T730DW",
            "attr": "표지 문구: 최대 인쇄 매수(잉크 세트)",
            "marks": ["#"],
            "basis": "표지 제품 사진 표기(DCP-T730DW)",
            "segments": [
                {"lines": [[410.3, 703.5, 468.7, 730.2]], "sha": "702c14302e69e453", "use": True},
                {"lines": [[483.7, 703.5, 542.2, 730.2]], "sha": "9e0c07d47cda0cb6", "use": True},
                {
                    "lines": [
                        [386.7, 704.7, 401.4, 727.6],
                        [386.7, 713.7, 403.7, 736.6],
                        [386.7, 718.2, 434.2, 755.3],
                        [483.7, 718.2, 507.6, 755.3],
                    ],
                    "sha": "24055aea67f50171",
                    "use": False,
                },
            ],
            "fmt": "최대 인쇄 매수 흑백 {0}, 컬러 {1}",
            "value_sha": "df45c7c8758f787d",
        }
    ],
    "bro_laser_l2805": [
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "빠른 인쇄 속도 (홍보 문구)",
            "marks": ["**"],
            "segments": [
                {
                    "lines": [
                        [111.5, 742.0, 245.3, 767.7],
                        [111.5, 754.0, 258.8, 779.7],
                        [111.5, 766.0, 152.0, 791.7],
                    ],
                    "sha": "968ec3e504deb674",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "abcf4e06eae527cb",
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "자동 양면 인쇄 용지 절감 (홍보 문구)",
            "marks": ["*"],
            "segments": [
                {
                    "lines": [[111.5, 546.2, 229.1, 571.9], [111.5, 558.2, 226.1, 583.9]],
                    "sha": "a07c006b7ef65b16",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "d30fb09765ce0958",
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "N-in-1 인쇄 (홍보 문구)",
            "marks": [],
            "segments": [
                {
                    "lines": [
                        [380.8, 610.3, 519.7, 636.0],
                        [380.8, 622.3, 506.8, 648.0],
                        [380.8, 634.3, 450.0, 660.0],
                    ],
                    "sha": "c9486deefc087285",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "7394874e65c8085d",
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "저소음 모드 (홍보 문구)",
            "marks": [],
            "segments": [
                {
                    "lines": [[380.8, 531.0, 510.7, 556.7], [380.8, 543.0, 442.2, 568.7]],
                    "sha": "f602cf3fe69ff40f",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "e8813481767a1010",
        },
        {
            "page": 2,
            "model": "MFC-L2805DW",
            "attr": "간편한 연결 (홍보 문구)",
            "marks": ["**"],
            "segments": [
                {
                    "lines": [
                        [380.8, 741.3, 531.4, 767.1],
                        [380.8, 753.3, 552.7, 779.1],
                        [380.8, 765.3, 539.4, 791.1],
                        [380.8, 777.3, 465.4, 803.1],
                    ],
                    "sha": "1fb6d6dfe7c5fdac",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "0a50f1010bdace16",
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "제품 구성 아이콘 설명",
            "marks": [],
            "basis": "4쪽 제품 사진(MFC-L2805DW 표기)의 아이콘 설명",
            "segments": [
                {
                    "lines": [
                        [38.6, 630.1, 83.9, 640.7],
                        [44.5, 633.3, 83.9, 659.0],
                        [37.9, 651.7, 81.6, 662.3],
                    ],
                    "sha": "a6c2fb0eb78c327a",
                    "use": True,
                },
                {"lines": [[335.2, 462.7, 415.1, 488.4]], "sha": "6e08555a1a87f267", "use": True},
                {
                    "lines": [[51.7, 758.4, 106.8, 784.1], [72.2, 769.2, 104.4, 794.9]],
                    "sha": "82f95ee89e514d74",
                    "use": True,
                },
                {
                    "lines": [[493.2, 539.2, 563.3, 565.0], [493.2, 550.0, 527.3, 575.8]],
                    "sha": "203a005c0dbf481a",
                    "use": True,
                },
                {"lines": [[492.0, 783.9, 540.2, 809.6]], "sha": "912467a424781402", "use": True},
                {
                    "lines": [[529.7, 654.9, 575.1, 680.7], [529.7, 665.7, 562.1, 691.5]],
                    "sha": "44d16babd56829ac",
                    "use": True,
                },
                {
                    "lines": [[92.3, 521.2, 129.1, 546.9], [68.6, 532.0, 126.8, 557.7]],
                    "sha": "0667a93e414c4370",
                    "use": True,
                },
            ],
            "fmt": " / ",
            "value_sha": "b13e4eb2c0b862c1",
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "모바일 연결: Brother Mobile Connect App",
            "marks": [],
            "segments": [
                {
                    "lines": [[249.4, 206.1, 460.9, 231.9], [249.4, 216.9, 365.6, 242.7]],
                    "sha": "b30dd0aeff03847c",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "9f8146734571f01b",
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "모바일 연결: AirPrint",
            "marks": ["*"],
            "segments": [
                {
                    "lines": [[250.2, 287.5, 492.5, 313.3], [250.2, 298.3, 475.2, 324.1]],
                    "sha": "d05e31531120b1bd",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "aba34af8a840eb48",
        },
        {
            "page": 4,
            "model": "MFC-L2805DW",
            "attr": "모바일 연결: Mopria Print",
            "marks": [],
            "segments": [
                {
                    "lines": [[249.4, 375.3, 470.4, 401.1], [249.4, 386.1, 456.9, 411.9]],
                    "sha": "013a0edaaffe9272",
                    "use": True,
                }
            ],
            "fmt": " ",
            "value_sha": "51dac680f1ee7111",
        },
    ],
}
# 같은 쪽에 적힌 각주 정의(쪽 하단·본문 별표). 줄 좌표 + 정의 문장(표식 제외)의 해시.
PAGE_MARKS: dict[tuple[str, int], dict[str, dict]] = {
    ("bro_laser_l2805", 2): {
        "*": {"line": [45.4, 794.7, 70.0, 813.3], "sha": "50096077a11b5a68"},
        "**": {"line": [45.4, 802.5, 128.4, 821.1], "sha": "8c7e756e1bd9d199"},
    },
    ("bro_laser_l2805", 4): {"*": {"line": [45.4, 804.2, 105.7, 822.8], "sha": "9382916bbdb46738"}},
}
LINE_TOL = 0.6


def page_line_boxes(page) -> list[tuple[str, tuple[float, float, float, float]]]:
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            t = "".join(s["text"] for s in ln["spans"]).strip()
            if t:
                out.append((t, tuple(ln["bbox"])))
    return out


def text_sha(s: str) -> str:
    return hashlib.sha256(compact(s).encode("utf-8")).hexdigest()[:16]


def _line_at(lines, bbox) -> str:
    hit = [t for t, bb in lines if all(abs(bb[i] - bbox[i]) <= LINE_TOL for i in range(4))]
    if len(hit) != 1:
        raise ValueError(f"좌표 {bbox} 의 줄이 {len(hit)}개 (정확히 1개여야 함)")
    return hit[0]


def anchored_value(page, entry: dict) -> str:
    """앵커(좌표·해시)로 PDF 에서 값을 추출한다. 해시·값 SHA 가 맞지 않으면 ValueError."""
    lines = page_line_boxes(page)
    used: list[str] = []
    for seg in entry["segments"]:
        text = re.sub(r"\s+", " ", " ".join(_line_at(lines, bb) for bb in seg["lines"])).strip()
        if text_sha(text) != seg["sha"]:
            raise ValueError("줄 텍스트 해시 불일치 (쪽·좌표·원문이 달라짐)")
        if seg["use"]:
            used.append(text)
    fmt = entry["fmt"]
    value = fmt.format(*used) if "{" in fmt else fmt.join(used)
    if hashlib.sha256(value.encode("utf-8")).hexdigest()[:16] != entry["value_sha"]:
        raise ValueError("값 SHA 불일치 (추출 결과가 기존 값과 다름)")
    return value


def anchored_mark(page, anchor: dict) -> str:
    text = re.sub(r"^\*+\s*", "", _line_at(page_line_boxes(page), anchor["line"]))
    if text_sha(text) != anchor["sha"]:
        raise ValueError("각주 정의 줄 해시 불일치")
    return text


def build_curated_facts(
    pdf: Path, doc_id: str, legend: dict[str, tuple[str, int]]
) -> tuple[list[dict], list[str]]:
    cfg = DOCS[doc_id]
    problems: list[str] = []
    facts: list[dict] = []
    with pymupdf.open(pdf) as d:
        n = 0
        for q in QUOTES.get(doc_id, []):
            pg = q["page"]
            try:
                value = anchored_value(d[pg - 1], q)
            except ValueError as e:
                problems.append(f"{doc_id} p{pg} 앵커 검증 실패({q['attr']}): {e}")
                continue
            marks = {}
            for m in q["marks"]:
                anchor = PAGE_MARKS.get((doc_id, pg), {}).get(m)
                if anchor is not None:
                    try:
                        marks[m] = (anchored_mark(d[pg - 1], anchor), pg)
                    except ValueError as e:
                        problems.append(f"{doc_id} p{pg} 각주 표식 {m} 앵커 검증 실패: {e}")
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
                    value,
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
