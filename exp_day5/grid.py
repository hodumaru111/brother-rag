"""브로슈어 사양표 셀 복원기 (벡터 선 기반, 규칙 전용·API 0).

PyMuPDF find_tables 는 이 브로슈어의 사양표(선만 그려진 병합 셀 표)를 인식하지 못하고(0개),
텍스트 추출 순서만으로는 병합 셀이 어느 모델 열에 걸치는지 알 수 없다.
그래서 쪽의 벡터 선(get_drawings)으로 셀 경계를 복원하고, 각 글자 조각(span)을 셀에 배정한다.

- 열 귀속: 머리 행의 모델명 글자 중심 x 가 셀 [left,right] 안에 들어오면 그 셀이 그 열에 걸친다.
  (모델 열을 먼저 지우고 위치로 값을 맞추지 않는다. 범위 밖 모델 열도 그대로 복원한 뒤 귀속한다.)
- 각주 표식: 크기 FOOT_SIZE_MAX 미만이면서 표식 모양((i), i, #, ^, +, *, ※)인 글자 조각.
  본문 값에서 분리해 footnotes 로 보관한다. 그 외 위첨자(예: g/m² 의 2)는 본문에 남긴다.
- 각주 범례: 표 아래의 표식 + 이어지는 문장을 표식별로 묶는다(3단 배치 대응).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

FOOT_SIZE_MAX = 4.0
MODEL_HEAD = re.compile(
    r"^(?:(?:DCP|MFC|HL)-[A-Z]?\d{3,4}[A-Z]*)(?:\s*/\s*(?:DCP|MFC|HL)-[A-Z]?\d{3,4}[A-Z]*)*$"
)
MARK_RE = re.compile(r"^(?:\([ivx]+\)|[ivx]+|[#^+*※＊])$")
SUPER = {"2": "²", "3": "³"}
TOL = 1.0
LINE_DY = 2.5
MIN_HLINE = 20.0


@dataclass
class Span:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def small(self) -> bool:
        return self.size < FOOT_SIZE_MAX

    @property
    def marker(self) -> bool:
        return self.small and bool(MARK_RE.match(self.text.strip()))


@dataclass
class Cell:
    left: float
    top: float
    right: float
    bottom: float
    spans: list[Span] = field(default_factory=list)

    def footnotes(self) -> list[str]:
        return [s.text.strip() for s in sorted(self.spans, key=lambda s: (s.cy, s.x0)) if s.marker]

    def lines(self) -> list[str]:
        return [t for t, _ in self.lines_x1()]

    def lines_x1(self) -> list[tuple[str, float]]:
        body = [s for s in self.spans if not s.marker]
        body.sort(key=lambda s: s.cy)
        clusters: list[list[Span]] = []
        for s in body:
            if clusters and abs(clusters[-1][0].cy - s.cy) <= LINE_DY:
                clusters[-1].append(s)
            else:
                clusters.append([s])
        out = []
        for cl in clusters:
            txt = ""
            for s in sorted(cl, key=lambda s: s.x0):
                t = s.text
                if s.small:  # 위첨자(예: g/m² 의 2)는 본문에 남긴다
                    t = SUPER.get(t.strip(), t.strip())
                txt += t
            out.append((txt, max(s.x1 for s in cl)))
        return out

    def text(self, wrapped_join: bool = False) -> str:
        """줄을 합친다. wrapped_join: 왼쪽 정렬 라벨에서 줄바꿈된 한글 낱말은 공백 없이 잇는다."""
        txt = ""
        prev_full = False
        for ln, x1 in self.lines_x1():
            if txt:
                if txt.endswith("-"):
                    pass
                elif (
                    wrapped_join
                    and not txt.endswith(" ")
                    and not ln.startswith(" ")
                    and (prev_full or (len(ln.strip()) <= 3 and " " not in ln.strip()))
                ):
                    pass  # 셀 폭을 꽉 채운 줄 뒤, 또는 공백 없는 3자 이하 조각 = 낱말 중간 줄바꿈
                else:
                    txt += " "
            txt += ln
            prev_full = x1 >= self.right - 8
        return re.sub(r"\s+", " ", txt).strip()

    def bbox(self) -> list[float]:
        return [
            round(self.left, 1),
            round(self.top, 1),
            round(self.right, 1),
            round(self.bottom, 1),
        ]


def segments(page) -> tuple[list, list]:
    hs, vs = [], []  # (y, x0, x1) / (x, y0, y1)
    for p in page.get_drawings():
        for it in p["items"]:
            if it[0] == "l":
                if p.get("color") is None:  # 채움 도형의 모서리일 뿐 스트로크 선이 아니다
                    continue
                a, b = it[1], it[2]
                if abs(a.y - b.y) < 0.5:
                    hs.append((a.y, min(a.x, b.x), max(a.x, b.x)))
                elif abs(a.x - b.x) < 0.5:
                    vs.append((a.x, min(a.y, b.y), max(a.y, b.y)))
            elif it[0] == "re":
                r = it[1]
                if r.height < 1.5 and r.width > 3:
                    hs.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
                elif r.width < 1.5 and r.height > 3:
                    vs.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
    w = page.rect.width
    vs = [v for v in vs if 2 < v[0] < w - 2]  # 쪽 가장자리 선은 표 경계가 아니다
    hs = [h for h in hs if h[2] - h[1] >= MIN_HLINE]  # 짧은 장식선은 셀 경계가 아니다
    return hs, vs


def page_spans(page) -> list[Span]:
    out = []
    for b in page.get_text("dict")["blocks"]:
        for ln in b.get("lines", []):
            for s in ln["spans"]:
                if not s["text"]:
                    continue
                x0, y0, x1, y1 = s["bbox"]
                f = s["font"]
                out.append(
                    Span(
                        s["text"],
                        x0,
                        y0,
                        x1,
                        y1,
                        s["size"],
                        "Bold" in f or "-Bd" in f or f.endswith("-B"),
                    )
                )
    return out


def _cell_rect(hs, vs, cx, cy, table_l, table_r):
    lefts = [x for x, a, b in vs if x <= cx + 0.01 and a - TOL <= cy <= b + TOL]
    rights = [x for x, a, b in vs if x > cx and a - TOL <= cy <= b + TOL]
    tops = [y for y, a, b in hs if y <= cy and a - TOL <= cx <= b + TOL]
    bots = [y for y, a, b in hs if y > cy and a - TOL <= cx <= b + TOL]
    if not (tops and bots):
        return None
    return (max(lefts, default=table_l), max(tops), min(rights, default=table_r), min(bots))


def header_columns(spans: list[Span]) -> list[dict]:
    cols = []
    for s in spans:
        if s.bold and not s.small and MODEL_HEAD.match(s.text.strip()):
            names = [n.strip() for n in s.text.split("/")]
            cols.append({"names": names, "raw": s.text.strip(), "cx": s.cx, "y": s.cy})
    if cols:  # 가장 위 머리 행의 것만
        top = min(c["y"] for c in cols)
        cols = [c for c in cols if abs(c["y"] - top) < 8]
    return sorted(cols, key=lambda c: c["cx"])


def extract_grid(page) -> dict:
    """한 쪽의 사양표를 행·셀로 복원. 표가 없으면 rows=[]."""
    spans = page_spans(page)
    hs, vs = segments(page)
    cols = header_columns(spans)
    if not cols or not vs:
        return {"columns": [], "rows": [], "legend": {}, "notes": []}
    # 표 좌우 경계는 가로선의 범위로 구한다(바깥 세로선이 없는 표도 있다)
    table_l = min(a for _, a, _ in hs)
    table_r = max(b for _, _, b in hs)
    head_y = max(c["y"] for c in cols)
    table_bottom = max(y for y, *_ in hs)
    cells: dict[tuple, Cell] = {}
    below: list[Span] = []
    for s in spans:
        if s.cy <= head_y + 1:  # 머리(모델 이미지·이름 영역) 이하만 본문
            continue
        if s.cy > table_bottom + 1:
            below.append(s)
            continue
        rect = _cell_rect(hs, vs, s.cx, s.cy, table_l, table_r)
        if rect is None:
            below.append(s)
            continue
        key = tuple(round(v, 1) for v in rect)
        cells.setdefault(key, Cell(*key)).spans.append(s)
    rows_by = defaultdict(list)
    for k, c in cells.items():
        if c.text() or c.footnotes():
            rows_by[(k[1], k[3])].append(c)
    rows, section = [], None
    for top, bottom in sorted(rows_by):
        cs = sorted(rows_by[(top, bottom)], key=lambda c: c.left)
        if len(cs) == 1 and cs[0].right - cs[0].left >= (table_r - table_l) * 0.95:
            section = cs[0].text(wrapped_join=True)
            rows.append({"kind": "section", "top": round(top, 1), "section": section})
            continue
        label = next((c for c in cs if c.left <= table_l + TOL), None)
        vals = [c for c in cs if c is not label]
        rows.append(
            {
                "kind": "row",
                "top": round(top, 1),
                "section": section,
                "label": label.text(wrapped_join=True) if label else "",
                "label_footnotes": label.footnotes() if label else [],
                "label_bbox": label.bbox() if label else None,
                "cells": [
                    {
                        "lines": [re.sub(r"\s+", " ", ln).strip() for ln in c.lines()],
                        "text": c.text(),
                        "footnotes": c.footnotes(),
                        "bbox": c.bbox(),
                        "columns": [
                            i
                            for i, col in enumerate(cols)
                            if c.left - TOL <= col["cx"] <= c.right + TOL
                        ],
                    }
                    for c in vals
                ],
            }
        )
    return {
        "columns": [{"names": c["names"], "raw": c["raw"], "cx": round(c["cx"], 1)} for c in cols],
        "rows": rows,
        "legend": parse_legend(below),
        "notes": below_notes(below),
    }


def below_notes(below: list[Span]) -> list[str]:
    """표 아래에서 각주 표식이 붙지 않은 안내문 줄(예: '정보는 발행 당시 기준으로…')."""
    marks = [s for s in below if s.marker]
    lines: list[dict] = []
    for t in sorted((s for s in below if not s.marker), key=lambda s: (round(s.cy), s.x0)):
        if lines and abs(lines[-1]["cy"] - t.cy) < LINE_DY and 0 <= t.x0 - lines[-1]["x1"] < 5:
            lines[-1]["text"] += t.text
            lines[-1]["x1"] = t.x1
        else:
            lines.append({"text": t.text, "x0": t.x0, "x1": t.x1, "cy": t.cy})
    out = []
    for ln in lines:
        if not ln["text"].strip():
            continue
        if any(
            m.x1 <= ln["x0"] + 3 and ln["x0"] - m.x1 < 14 and m.cy <= ln["cy"] + 3 for m in marks
        ):
            continue  # 범례 줄
        out.append(re.sub(r"\s+", " ", ln["text"]).strip())
    return out


def parse_legend(below: list[Span]) -> dict[str, str]:
    """표 아래 표식 + 이어지는 문장 → {표식: 문장}. 3단 배치라 표식의 열(x)·위치로 배정한다."""
    marks = [s for s in below if s.marker]
    texts = [s for s in below if not s.marker]
    legend: dict[str, list] = {m.text.strip(): [] for m in marks}
    lines: list[dict] = []
    for t in sorted(texts, key=lambda s: (round(s.cy), s.x0)):
        if lines and abs(lines[-1]["cy"] - t.cy) < LINE_DY and 0 <= t.x0 - lines[-1]["x1"] < 5:
            lines[-1]["text"] += t.text
            lines[-1]["x1"] = t.x1
        else:
            lines.append({"text": t.text, "x0": t.x0, "x1": t.x1, "cy": t.cy, "y0": t.y0})
    for ln in lines:
        if not ln["text"].strip():
            continue
        cand = [
            m
            for m in marks
            if m.x1 <= ln["x0"] + 3 and ln["x0"] - m.x1 < 14 and m.cy <= ln["cy"] + 3
        ]
        if not cand:
            continue
        m = max(cand, key=lambda m: m.cy)
        legend[m.text.strip()].append((ln["cy"], ln["text"].strip()))
    return {
        k: re.sub(r"\s+", " ", " ".join(t for _, t in sorted(v))) for k, v in legend.items() if v
    }
