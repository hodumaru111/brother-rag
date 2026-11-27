"""안전한 수치·단위 처리 (LLM 호출 0). 같은 물리량 안에서 정확한 환산이 가능한 단위만 바꾼다.

원칙
- 환산은 같은 차원(질량 kg/g, 길이 mm/cm/m, 시간 초/분, 저장 용량 KB/MB/GB) 안에서만 한다. 다른 차원은 비교하지 않는다(UNKNOWN).
- ipm·ppm·cpm(속도 기준이 다름), dpi, dB, 매, 페이지, W 는 서로 환산하지 않고 단위가 같아야 같은 차원이다.
- 한 칸에 같은 차원의 값이 둘 이상이고 서로 다르면(예: 가로·세로·높이 mm, 모드별 값) 어느 값인지 고를 수 없으므로 판단하지 않는다.
- 용지 평량(80g/m²)처럼 '/' 가 붙은 복합 단위는 값으로 읽지 않는다.
질문·사실 문자열만 보며 qid·정답 문구는 보지 않는다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# 단위 → (차원, 그 차원 기준 단위로의 배수)
UNITS: dict[str, tuple[str, float]] = {
    "kg": ("mass", 1000.0),
    "g": ("mass", 1.0),
    "mm": ("length", 1.0),
    "cm": ("length", 10.0),
    "m": ("length", 1000.0),
    "ms": ("time", 0.001),
    "초": ("time", 1.0),
    "분": ("time", 60.0),
    "KB": ("data", 1.0),
    "MB": ("data", 1024.0),
    "GB": ("data", 1024.0 * 1024.0),
    "dB": ("noise", 1.0),
    "dpi": ("dpi", 1.0),
    "매": ("sheets", 1.0),
    "페이지": ("pages", 1.0),
    "ipm": ("ipm", 1.0),
    "ppm": ("ppm", 1.0),
    "cpm": ("cpm", 1.0),
    "W": ("power", 1.0),
}
BASE_UNIT = {dim: u for u, (dim, mult) in UNITS.items() if mult == 1.0}  # 차원별 기준 단위
_UNIT_RX = "|".join(sorted((re.escape(u) for u in UNITS), key=len, reverse=True))
NUM_UNIT = re.compile(rf"(\d[\d,]*(?:\.\d+)?)\s*({_UNIT_RX})(?:\(A\))?(?![A-Za-z가-힣]*/|[A-Za-z])")
CMP_WORDS = [
    (r"이상|넘는|넘게|보다\s*(?:많|크|높|무거|넓|길)\S*", ">="),
    (r"이하|까지|보다\s*(?:적|작|낮|가벼|좁|짧)\S*", "<="),
    (r"초과", ">"),
    (r"미만", "<"),
]
_CMP_RX = "|".join(w for w, _ in CMP_WORDS)
THRESHOLD = re.compile(rf"(\d[\d,]*(?:\.\d+)?)\s*({_UNIT_RX})\s*({_CMP_RX})")
_CANON = {u.lower(): u for u in UNITS}


@dataclass
class Threshold:
    value: float
    unit: str  # 정규 단위(kg, mm …)
    op: str  # >= <= > <
    pos: int  # 질문 안 위치(항목 연결용)
    text: str

    @property
    def dim(self) -> str:
        return UNITS[self.unit][0]

    def check(self, v: float, unit: str) -> bool | None:
        """사실 값 (v, unit) 이 조건을 만족하는가. 차원이 다르면 None(판단 불가)."""
        c = convert(v, unit, self.unit)
        if c is None:
            return None
        return {
            ">=": c >= self.value,
            "<=": c <= self.value,
            ">": c > self.value,
            "<": c < self.value,
        }[self.op]


def canon(unit: str) -> str | None:
    return _CANON.get(unit.lower().replace("(a)", ""))


def convert(v: float, src: str, dst: str) -> float | None:
    """같은 차원 안에서만 환산한다. 다른 차원이면 None."""
    a, b = UNITS.get(src), UNITS.get(dst)
    if not a or not b or a[0] != b[0]:
        return None
    return v * a[1] / b[1]


def parse_thresholds(question: str) -> list[Threshold]:
    out: list[Threshold] = []
    for m in THRESHOLD.finditer(question):
        unit = canon(m.group(2))
        if unit is None:
            continue
        word = m.group(3)
        op = next(o for rx, o in CMP_WORDS if re.fullmatch(rx, word))
        out.append(Threshold(float(m.group(1).replace(",", "")), unit, op, m.start(), m.group(0)))
    return out


def values_in_dim(text: str, dim: str) -> list[tuple[float, str]]:
    """문자열 안에서 지정한 차원의 (값, 단위) 후보 전부."""
    out: list[tuple[float, str]] = []
    for m in NUM_UNIT.finditer(text or ""):
        unit = canon(m.group(2))
        if unit and UNITS[unit][0] == dim:
            out.append((float(m.group(1).replace(",", "")), unit))
    return out


def judge(thr: Threshold, value_text: str) -> tuple[str, str]:
    """(상태, 사유). 상태: TRUE/FALSE/UNKNOWN 문자열. 후보가 없거나 서로 다른 후보가 여럿이면 UNKNOWN."""
    cands = values_in_dim(value_text, thr.dim)
    if not cands:
        return "UNKNOWN", f"no_value_in_dimension:{thr.dim}"
    if thr.dim == "dpi" and re.search(r"\d\s*[xX×]\s*\d", value_text):
        return (
            "UNKNOWN",
            "ambiguous_values:dpi_pair",
        )  # 'A x B dpi' 에서 앞 값은 단위가 생략돼 읽히지 않는다
    oks = {thr.check(v, u) for v, u in cands}
    if (
        len(oks) > 1
    ):  # 후보 값들이 조건을 달리 만족하면 어느 값인지 고를 수 없다(측정 조건·방향 불명)
        return "UNKNOWN", f"ambiguous_values:{thr.dim}"
    ok = next(iter(oks))
    shown = "/".join(f"{v:g}{u}" for v, u in cands)
    return ("TRUE" if ok else "FALSE"), f"numeric:{shown}"
