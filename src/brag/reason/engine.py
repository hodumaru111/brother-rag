"""결정론적 추론 엔진 (LLM 호출 0, 기본 꺼짐) — 구조화 사실 저장소 위에서 질문 일부를 코드로 판단한다.

사실 구조: model / attribute / value / unit / condition(측정 모드·기준) / applicability / exception(각주) / provenance(문서·쪽·청크).
원천은 기존 D1 관계 사실(facts.jsonl)이다. 신규 PDF 전처리·재임베딩 없음. 질문 문구·qid·gold 를 보지 않는다(규칙은 데이터의 항목명·구역명·값 어휘와
일반 연산 어휘뿐).

3상태(Kleene) 판단
  TRUE     해당 칸에 값이 기재됨(조건 한정어가 있으면 그 조건 값이 기재됨)
  FALSE    기재된 값끼리 비교해 서로 다름이 확인됨(같은지 묻는 질문의 비교 결과)
  UNKNOWN  칸이 없거나 '-' 표기만 있거나 요청한 조건·용어가 값에 기재되지 않음 — 자료에 없는 것을 FALSE 로 확정하지 않는다
측정 조건(모드·기준·단위)이 다른 값은 같은 값으로 취급하지 않는다(비교 불가 = UNKNOWN).

지원 질문 유형: filter(모델 집합에서 조건 AND/OR/NOT 으로 고르기), lookup(모델별 항목 값·'-'·미기재 구분), compare(같은가/가장 큰 모델).
범위 밖(절차·방법, 설명서 교차, 사실이 없는 항목, 저장소에 없는 모델 등)은 plan 이 None → 호출자는 기존 RAG 로 fallback 한다.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from brag.reason.match import (
    PROCEDURAL,
    asked_dims,
    compatible,
    fact_dims,
    procedural_reason,
    uncovered,
)
from brag.reason.units import (
    BASE_UNIT,
    THRESHOLD,
    UNITS,
    Threshold,
    canon,
    convert,
    judge,
    parse_thresholds,
    values_in_dim,
)

TRUE, FALSE, UNKNOWN = "TRUE", "FALSE", "UNKNOWN"
FUNCTION_LISTS = {
    "기능",
    "주요기능",
}  # 제품이 가진 기능 전체를 나열한 칸(목록에 없음 = 해당 기능 없음으로 판단하는 유일한 예외)
NL = "\n"

PROCEDURE = PROCEDURAL  # 호환 별칭: 정의는 brag.reason.match
OP_EQ = re.compile(r"같은가|같나|같은지|동일|다른가|다른지|차이")
OP_MAX = re.compile(
    r"가장\s*(?:큰|크|많|빠른|높|넓)|더\s*(?:큰|크|많|빠른|높|넓)|(?:최대|최고)\s*인\s*모델"
)
OP_MIN = re.compile(r"가장\s*(?:작|적|느린|낮|좁)|더\s*(?:작|적|느린|낮|좁)")
OP_NOT = re.compile(r"없는\s*모델|지원하지\s*않는|미지원|않는\s*모델|없는\s*것")
OP_OR = re.compile(r"거나|또는|혹은")
SELECT = re.compile(r"모델\s*(?:중|가운데|은|을|이|도)|어느\s*모델|어떤\s*모델|중\s*(?:에서)?")
# 조건 한정어(같은 항목에 값이 여러 개일 때 어느 값인지 고른다). 한정어가 값에 없으면 UNKNOWN.
QUALIFIERS = {
    "ADF": r"ADF|자동\s*문서\s*급지",
    "에코": r"에코",
    "ESAT": r"ESAT",
    "저소음": r"저소음",
}
# 항목 별칭: 질문 표현 → 사실 항목명(공백 제거) 일부. 데이터의 항목명·구역명에 일반 별칭을 더한 것이다.
ALIASES: list[tuple[str, list[str]]] = [
    (r"LCD|디스플레이|화면", ["디스플레이"]),
    (r"모바일\s*솔루션|모바일", ["모바일솔루션"]),
    (r"데스크[탑톱]\s*솔루션", ["데스크탑솔루션"]),
    (r"이메일\s*인쇄", ["이메일인쇄"]),
    (r"보더리스|테두리\s*없", ["보더리스인쇄"]),
    (r"양면\s*인쇄|자동\s*양면", ["양면인쇄"]),
    (r"운영\s*체제|OS", ["지원되는운영체제", "지원운영체제"]),
    (r"인터페이스", ["인터페이스"]),
    (r"소음", ["소음"]),
    (r"무게|중량", ["제품크기", "무게"]),
    (r"제품\s*크기|본체\s*크기|치수|크기\(W", ["제품크기", "크기"]),
    (r"스캔\s*속도", ["스캔속도"]),
    (r"스캔\s*해상도", ["스캔해상도", "해상도"]),
    (r"복사\s*해상도", ["복사해상도"]),
    (r"인쇄\s*해상도", ["인쇄해상도"]),
    (r"확대/?축소|배율|축소/?확대", ["확대/축소비율", "축소/확대비율"]),
    (r"모뎀", ["모뎀속도"]),
    (r"클라우드", ["Brother클라우드앱"]),
    (r"WebConnect|웹\s*커넥트", ["WebConnect"]),
    (r"Scan\s*To|스캔\s*투|스캔\s*기능", ["ScanTo기능"]),
    (r"표준\s*용지함", ["표준용지함"]),
    (r"수동\s*급지", ["수동급지대"]),
    (r"용지함|다목적|급지함", ["용지함용량"]),
    (r"인쇄\s*속도", ["인쇄속도"]),
    (r"복사\s*속도", ["복사속도"]),
    (r"첫\s*장\s*인쇄|FPOT", ["첫장인쇄시간"]),
    (r"관리\s*도구", ["관리도구"]),
    (r"N\s*in\s*1|N-in-1", ["Nin1복사", "복사기능"]),
    (r"드럼|토너|잉크\s*(?:수명|매수)", ["드럼", "표준토너", "대용량토너", "잉크"]),
]
ADF_PHRASE = re.compile(r"ADF\s*\(\s*자동\s*문서\s*급지대\s*\)|자동\s*문서\s*급지대|ADF", re.I)
# 값 용어 동의어: 질문 표현 → 값에 적히는 말. 해당 항목(키)과 함께 용어로 붙는다.
TERM_SYNONYMS: list[tuple[str, str, str]] = [
    (r"유선\s*LAN|이더넷", "이더넷", "인터페이스"),
    (r"Mopria", "Mopria", "모바일솔루션"),
    (r"AirPrint", "AirPrint", "모바일솔루션"),
    (r"Windows", "Windows", "지원되는운영체제"),
    (r"macOS", "macOS", "지원되는운영체제"),
]
SECTION_CLAUSES = {  # 구역 전체를 한 조건으로 보는 표현(구역 안 칸이 하나라도 값이면 TRUE, 모두 '-' 면 UNKNOWN)
    "팩스": ("팩스 기능", r"팩스"),
}
STOP = set(
    "기능 모델 지원 사용 있는 있고 있나 포함 가능 각각 어떤 얼마 몇 무엇 같은 알려 알려주세요 인가요 나요 입니다 중에 중에서 모두 해당 갖춘 이상 이하".split()
)


def compact(s: str) -> str:
    return re.sub(r"[\s·]+", "", s or "")


@dataclass
class Cell:
    model: str
    document_id: str
    page: int
    section: str | None
    attr: str
    attr_raw: str
    value: str
    status: str
    unit: list[str]
    modes: list[str]
    standards: list[str]
    footnotes: dict[str, str]
    chunk_ids: list[str]
    applicability: dict

    @property
    def dash(self) -> bool:
        return self.status == "dash_marked"

    def has(self, token: str) -> bool:
        return compact(token).lower() in compact(self.value + " " + " ".join(self.modes)).lower()


@dataclass
class Clause:
    kind: str  # attr | section
    key: list[str]  # attr: 항목명 후보 / section: [구역명]
    terms: list[str] = field(default_factory=list)  # 값에 기재돼야 하는 용어
    qualifier: str | None = None
    aux: bool = False  # 보조 근거 줄(판정 논리에는 넣지 않고 값만 보여 준다)
    link: Clause | None = field(
        default=None, repr=False, compare=False
    )  # 보조 줄이 짝지어진 구역 요구(같은 객체)
    negate: bool = False  # '~가 없는/않는' — 이 요구의 TRUE/FALSE 를 뒤집는다(UNKNOWN 은 그대로)
    cmps: list[Threshold] = field(
        default_factory=list
    )  # 수치 조건(예: 9kg 이하) — 단위가 같은 차원일 때만 환산해 비교한다
    pos: int | None = field(default=None, compare=False)  # 질문 안 위치(절별 극성·연결어 해석용)
    end: int | None = field(default=None, compare=False)


@dataclass
class Plan:
    kind: str  # filter | lookup | compare
    models: list[str]
    clauses: list[Clause]
    op: str  # AND | OR | NOT | EQ | MAX | MIN | NONE
    unresolved: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)  # 질문이 묻는 속성 차원과 맞지 않아 버린 항목
    uncovered: list[str] = field(default_factory=list)  # 묻는 차원 중 사실로 다루지 못하는 것
    unaccounted: list[str] = field(
        default_factory=list
    )  # 질문에 나온 항목·모드 약어 중 어느 요구사항에도 반영되지 않은 것
    asked: list[str] = field(
        default_factory=list
    )  # 질문이 묻는 속성 차원(비교 시 어느 수치를 쓸지 고른다)
    partial: bool = (
        False  # 질문 일부만 이해한 경우 확인된 사실만 참고로 보여 주는 계획(결론·판정 없음)
    )


@dataclass
class Verdict:
    plan: Plan
    rows: list[dict]  # {model, clause, state, cells, why}
    result: dict  # kind별 요약
    chunk_ids: list[str]  # 판단 근거 청크(실제 원문)


class FactStore:
    def __init__(self, cells: list[Cell]) -> None:
        self.cells = [c for c in cells if c.status != "promotional"]
        self.models = {c.model for c in self.cells}
        self.by_model: dict[str, list[Cell]] = {}
        for c in self.cells:
            self.by_model.setdefault(c.model, []).append(c)
        self.attr_names = {compact(c.attr) for c in self.cells}
        self.sections = {compact(c.section or "") for c in self.cells if c.section}
        # 값 어휘: 항목마다 값에 나타나는 용어(콤마·슬래시 등으로 쪼갠 토큰)
        self.vocab: set[str] = set()
        self.vocab_all: set[str] = (
            set()
        )  # 값 + 측정 모드·기준 약어(FCOT·ESAT 등): 질문에 나온 약어가 반영됐는지 볼 때만 쓴다
        for c in self.cells:
            for t in re.findall(TOKEN, c.value):
                self.vocab.add(t.lower())
            for t in re.findall(TOKEN, c.value + " " + " ".join(c.modes + c.standards)):
                self.vocab_all.add(t.lower())

    @classmethod
    def load(cls, path: str | Path) -> FactStore:
        cells = []
        for ln in Path(path).read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            f = json.loads(ln)
            cells.append(
                Cell(
                    model=f["model"],
                    document_id=f["document_id"],
                    page=f.get("pdf_page") or 0,
                    section=f.get("section"),
                    attr=f["attribute_normalized"],
                    attr_raw=f.get("attribute_raw", ""),
                    value=f.get("value_raw", ""),
                    status=f.get("value_status", "stated"),
                    unit=list(f.get("unit") or []),
                    modes=list(f.get("measurement_mode") or []),
                    standards=list(f.get("measurement_standard") or []),
                    footnotes=dict(f.get("footnote_texts") or {}),
                    chunk_ids=list(f.get("source_chunk_ids") or []),
                    applicability=dict(f.get("applicability") or {}),
                )
            )
        return cls(cells)

    def function_list_has(self, term: str) -> bool:
        """어느 모델이든 제품 '기능' 목록에 이 기능이 적혀 있는가 — 목록이 그 기능의 유무를 구분하는 항목인지(목록 미기재 = 없음의 근거가 되는지) 판단한다."""
        return any(
            c.has(term)
            for c in self.cells
            if compact(c.attr) in {compact(f) for f in FUNCTION_LISTS}
        )

    def find(self, model: str, clause: Clause) -> list[Cell]:
        out = []
        for c in self.by_model.get(model, []):
            if clause.kind == "section":
                if compact(c.section or "") == compact(clause.key[0]):
                    out.append(c)
            elif compact(c.attr) in {compact(k) for k in clause.key}:
                out.append(c)
        return out


TOKEN = r"[A-Za-z][A-Za-z0-9+\-]{1,}|[가-힣]{2,}|\d+(?:\.\d+)?(?:매|초|kg|dB|dpi|%|페이지|GHz|MB)?"


def _pos(pat: str, question: str) -> int | None:
    m = re.search(pat, question, re.I)
    return m.start() if m else None


def _at(pat: str, question: str) -> dict:
    m = re.search(pat, question, re.I)
    return {"pos": m.start(), "end": m.end()} if m else {}


NEG_CUE = re.compile(r"없|않|미지원|제외|못\s*하")
OWN_PRED = re.compile(r"있|없|않|지원|포함|가진|갖춘|가능|이고|이며|이면서|하고|면서|제외")
CONN_OR = re.compile(r"거나|또는|혹은")


def _attach_thresholds(
    thresholds: list[Threshold], main: list[Clause], store: FactStore
) -> list[str]:
    """수치 조건을 값에 같은 차원의 수치가 있는 항목에 붙인다. 붙일 곳이 없거나 모호하면 그 조건 문구를 돌려준다(부분 이해 → 전체 결론 보류)."""
    left: list[str] = []
    for t in thresholds:
        cands = [
            c
            for c in main
            if any(
                values_in_dim(cell.value, t.dim) for m in store.models for cell in store.find(m, c)
            )
        ]
        if len(cands) > 1:
            before = [c for c in cands if c.pos is not None and c.pos < t.pos]
            cands = [max(before, key=lambda c: c.pos or 0)] if before else []
        if len(cands) == 1:
            cands[0].cmps.append(t)
        else:
            left.append(t.text)
    return left


def _polarity_pass(question: str, main: list[Clause], op: str) -> tuple[str | None, str]:
    """절마다 극성(~없는/않는)과 절 사이 연결어(AND/OR)를 읽어 clause.negate 와 op 를 정한다.
    해석이 불확실하면(위치 불명·AND/OR 혼합·부정 표현이 어느 절에 걸리는지 불명) (None, 사유) → 호출자는 RAG 로 fallback."""
    if len(main) == 1:
        if op == "NOT":
            main[0].negate = True
        return op, "ok"
    if any(c.pos is None or c.end is None for c in main):
        return (None, "polarity_unresolved") if op in ("NOT", "OR") else (op, "ok")
    order = sorted(main, key=lambda c: c.pos or 0)
    segs: list[str] = []
    for i, c in enumerate(order):
        nxt = order[i + 1].pos if i + 1 < len(order) else len(question)
        segs.append(question[c.end : nxt])
    pol = [False] * len(order)
    for i in range(len(order) - 1, -1, -1):
        shared = i + 1 < len(order) and not OWN_PRED.search(segs[i])
        pol[i] = pol[i + 1] if shared else bool(NEG_CUE.search(segs[i]))
    between = segs[:-1]
    has_or = any(CONN_OR.search(b) for b in between)
    has_and = any(OWN_PRED.search(b) and not CONN_OR.search(b) for b in between)
    if has_or and has_and:
        return None, "mixed_connectors"
    if op == "NOT" and not any(pol):
        return None, "polarity_unresolved"
    for c, n in zip(order, pol, strict=True):
        c.negate = n
    new_op = "OR" if has_or else "AND"
    if new_op == "AND" and all(pol):
        new_op = "NOT"
    return new_op, "ok"


def _tokens(q: str) -> list[str]:
    return [t for t in re.findall(TOKEN, q) if t not in STOP]


def analyze(
    question: str, models: list[str], store: FactStore, subqueries: list[str] | None = None
) -> Plan | None:
    return analyze_ex(question, models, store, subqueries)[0]


def analyze_ex(
    question: str,
    models: list[str],
    store: FactStore,
    subqueries: list[str] | None = None,
    partial_ok: bool = False,
) -> tuple[Plan | None, dict]:
    """질문 → (Plan, 판단 정보). 지원 범위 밖이면 Plan=None(= 기존 RAG fallback)이고 info['reason'] 에 사유를 담는다.

    subqueries: 파이프라인의 질문 분해 결과(하위 검색어). 항목 발견에만 쓰고(질문에서 못 찾은 항목을 보충) 용어·연산에는 쓰지 않는다.
    """
    if not models:
        return None, {"reason": "no_model"}
    if not set(models) <= store.models:
        return None, {
            "reason": "model_not_in_store"
        }  # 저장소에 없는 모델(브로슈어 밖) — 임의로 좁히거나 확정하지 않는다
    why = procedural_reason(question)
    if why:
        return None, {"reason": why}  # 절차·설치·설정·교차 문서 질문은 규칙으로 처리하지 않는다
    quals = [k for k, p in QUALIFIERS.items() if re.search(p, question, re.I)]
    # ADF 는 다른 항목(스캔 속도 등)과 함께 물으면 '조건'이므로 별칭 매칭에서 지운다
    # ADF 의 매수·폭·길이를 직접 물으면 ADF 는 '대상 항목'이고, 스캔 속도·해상도처럼 다른 항목의 조건으로 쓰이면 '조건 한정어'다
    adf_entity = "ADF" in quals and bool(asked_dims(question) & {"capacity", "extent"})
    qtext = ADF_PHRASE.sub(" ", question) if "ADF" in quals and not adf_entity else question
    thresholds = parse_thresholds(question)
    qtext = THRESHOLD.sub(" ", qtext)  # 수치 조건 문구(9kg 이하)는 값 용어가 아니라 비교 조건이다
    clauses: list[Clause] = []
    seen: set[str] = set()
    trigger: list[str] = []
    device_weight = "용지" not in question or re.search(
        r"제품\s*무게|본체\s*무게|기기\s*무게", question
    )
    for pat, keys in ALIASES:
        m = re.search(pat, qtext, re.I)
        if m and keys[0] == "제품크기" and "무게" in pat and not device_weight:
            m = None  # '용지 무게' 는 제품 무게가 아니다
        if m:
            avail = [k for k in keys if compact(k) in store.attr_names]
            qtext = (
                qtext[: m.start()] + " " + qtext[m.end() :]
            )  # 쓴 구절은 지운다(일반 별칭이 다시 잡지 않게)
            if avail and avail[0] not in seen:
                seen.add(avail[0])
                clauses.append(Clause("attr", avail, **_at(pat, question)))
    for sq in subqueries or []:  # 질문 분해 결과 재사용: 질문 본문에서 못 찾은 항목만 보충
        for pat, keys in ALIASES:
            if re.search(pat, ADF_PHRASE.sub(" ", sq), re.I):
                avail = [k for k in keys if compact(k) in store.attr_names]
                if clauses and avail and avail[0] not in seen:
                    seen.add(avail[0])
                    clauses.append(Clause("attr", avail))
    implied: list[tuple[str, str]] = []
    for pat, term, key in TERM_SYNONYMS:
        m = re.search(pat, qtext, re.I)
        if m and compact(key) in store.attr_names:
            qtext = qtext[: m.start()] + " " + qtext[m.end() :]
            if key not in seen:
                seen.add(key)
                clauses.append(Clause("attr", [key], **_at(pat, question)))
            implied.append((key, term))
    qc = compact(qtext)
    if (
        "ADF" in quals
        and (adf_entity or not clauses)
        and compact("자동문서급지대") in store.attr_names
        and "자동문서급지대" not in seen
    ):
        seen.add("자동문서급지대")
        clauses.append(Clause("attr", ["자동문서급지대"], **_at(ADF_PHRASE.pattern, question)))
        quals = [q for q in quals if q != "ADF"]
    for word, (section, pat) in SECTION_CLAUSES.items():
        if re.search(pat, qtext) and compact(section) in store.sections:
            if not any(compact("모뎀속도") in {compact(a) for a in c.key} for c in clauses):
                sec_cl = Clause("section", [section], **_at(pat, question))
                clauses.append(sec_cl)
                trigger.append(compact(word).lower())
                if (
                    compact("기능") in store.attr_names
                ):  # 기능 목록에 그 기능이 있는지도 함께 보여 준다(참고·교차 확인용 — 목록이 모든 기능을 나열한다고 가정하지 않는다)
                    clauses.append(Clause("attr", ["기능"], terms=[word], aux=True, link=sec_cl))

    def listed_in_values(
        name: str,
    ) -> bool:  # 이미 잡힌 항목의 값 어휘에 들어 있는 말은 항목이 아니라 용어다
        return any(
            name in compact(c.value)
            for cl in clauses
            for m in store.models
            for c in store.find(m, cl)
        )

    for name in sorted(
        store.attr_names, key=len, reverse=True
    ):  # 항목명 직접 언급(별칭에 없는 항목)
        if (
            len(name) >= 4
            and name in qc
            and not any(name in {compact(k) for k in c.key} for c in clauses)
            and not listed_in_values(name)
        ):
            clauses.append(Clause("attr", [name]))
            trigger.append(name.lower())
    if not [c for c in clauses if not c.aux]:
        return None, {"reason": "no_clause"}
    # 질문이 묻는 속성 차원(매수·폭/길이·속도·해상도…)과 맞지 않는 항목은 같은 항목으로 보지 않는다(키워드 일치만으로 매칭 금지)
    asked = asked_dims(question)
    dropped: list[str] = []
    if asked:
        kept: list[Clause] = []
        for c in clauses:
            if c.aux:
                kept.append(c)
                continue
            cdims: set[str] = set()
            for m in store.models:
                for cell in store.find(m, c):
                    cdims |= fact_dims(cell.attr, cell.unit, cell.value)
            if compatible(asked, cdims):
                kept.append(c)
            else:
                dropped.append(c.key[0])
        clauses = kept
        if not [c for c in clauses if not c.aux]:
            return None, {"reason": "dim_mismatch", "asked": sorted(asked), "dropped": dropped}
    for key, term in implied:
        for c in clauses:
            if key in c.key and term not in c.terms:
                c.terms.append(term)
    attr_words = {compact(k).lower() for c in clauses for k in c.key} | set(trigger)
    terms: list[str] = []
    for t in _tokens(
        qtext
    ):  # 값 용어는 변별력이 큰 것만: 영문 용어(USB·OCR), 단위 있는 수치(80매)·소수(1.8)
        tl = t.lower()
        discriminative = (
            re.fullmatch(r"[A-Za-z][A-Za-z0-9+\-]{2,}", t)
            and not re.fullmatch(r"[A-Z]{2,4}-[A-Z0-9]+", t)
        ) or (
            re.fullmatch(r"\d+(?:\.\d+)?(?:매|초|kg|dB|dpi|%|페이지|GHz|MB)", t)
            or re.fullmatch(r"\d+\.\d+", t)
        )
        if not discriminative or tl not in store.vocab or t in terms:
            continue
        if any(tl in a or a in tl for a in attr_words):
            continue
        terms.append(t)
    unattached = _attach_thresholds(thresholds, [c for c in clauses if not c.aux], store)
    op = "NONE"
    if OP_EQ.search(question):
        op = "EQ"
    elif OP_MAX.search(question):
        op = "MAX"
    elif OP_MIN.search(question):
        op = "MIN"
    elif OP_NOT.search(question):
        op = "NOT"
    elif OP_OR.search(question):
        op = "OR"
    elif (
        len([c for c in clauses if not c.aux]) > 1 and SELECT.search(question) and len(models) >= 2
    ):
        op = "AND"
    kind = "lookup"
    if op in ("EQ", "MAX", "MIN"):
        kind = "compare"
    elif len(models) >= 2 and (op in ("AND", "OR", "NOT") or SELECT.search(question)):
        kind = "filter"  # 모델 집합에서 고르는 판정은 질문에 모델이 둘 이상일 때만(한 모델은 조회)
    main = [c for c in clauses if not c.aux]
    if kind != "compare":
        for t in terms:  # 용어는 그 용어가 값에 나오는 항목(전 모델 기준)에, 없으면 항목이 하나일 때 그 항목에 붙인다
            owner = [
                c
                for c in main
                if any(cell.has(t) for m in store.models for cell in store.find(m, c))
            ]
            target = owner[0] if owner else (main[0] if len(main) == 1 else None)
            if target is not None:
                target.terms.append(t)
    if len(quals) == 1:
        for c in main:
            c.qualifier = quals[0]
    if kind == "lookup" and any(c.cmps for c in main):
        kind = "filter"  # 수치 조건이 있으면 값을 알려 주는 조회가 아니라 조건 판정이다(모델이 하나여도)
        if op == "NONE":
            op = "AND"
    if kind == "filter" and op == "NONE":
        op = "AND"
    if (
        kind == "filter"
        and op == "AND"
        and len(main) == 1
        and not main[0].terms
        and not main[0].qualifier
        and not main[0].cmps
    ):
        kind, op = "lookup", "NONE"  # 걸러 낼 조건이 없는 항목 한 개: 판정이 아니라 조회다
    main = [c for c in clauses if not c.aux]
    accepted_dims: list[set[str]] = []
    for c in main:
        d: set[str] = set()
        for m in store.models:
            for cell in store.find(m, c):
                d |= fact_dims(cell.attr, cell.unit, cell.value)
        accepted_dims.append(d)
    unc = sorted(uncovered(asked, accepted_dims)) if asked else []
    # 질문에 나온 모드·항목 약어(FCOT·ESAT·USB 등 영문 약어, 저장소 어휘에 있는 것)가 어느 요구사항에도 반영되지 않았으면 '일부만 이해한 질문'
    covered_words = {compact(k).lower() for c in clauses for k in c.key} | {
        t.lower() for c in clauses for t in c.terms
    }
    covered_words |= {c.qualifier.lower() for c in clauses if c.qualifier}
    unacc = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9/]{2,}", question):
        wl = w.lower()
        if (
            re.fullmatch(r"[A-Za-z]{2,4}-[A-Za-z0-9]+", w)
            or w.upper() == "ADF"
            and not adf_entity
            and "ADF" in quals
        ):
            continue
        if (
            wl in store.vocab_all
            and wl not in covered_words
            and not any(wl in cw or cw in wl for cw in covered_words | set(trigger))
        ):
            if wl not in {
                x.lower()
                for pat, _ in ALIASES
                for x in re.findall(r"[A-Za-z]{3,}", pat)
                if re.search(pat, question, re.I)
            }:
                unacc.append(w)
    unacc = list(dict.fromkeys(unacc + unattached))
    polarity_reason = "ok"
    if kind == "filter":
        new_op, polarity_reason = _polarity_pass(question, [c for c in clauses if not c.aux], op)
        if new_op is not None:
            op = new_op
    main_now = [c for c in clauses if not c.aux]
    pol_all = [c.negate for c in main_now]
    info = {
        "reason": "ok",
        "polarity": "negative"
        if pol_all and all(pol_all)
        else "mixed"
        if any(pol_all)
        else "positive",
        "asked": sorted(asked),
        "dropped": dropped,
        "uncovered": unc,
        "unaccounted": unacc,
    }
    if polarity_reason != "ok":
        return None, {**info, "reason": polarity_reason}
    if kind in ("filter", "compare") and (dropped or unc or unacc):
        # 복합 질문의 일부만 판단 가능하면 전체 결론(판정·비교)을 확정하지 않는다 → 기존 RAG.
        # partial_ok 이면 결론 없이 '이해한 부분의 확인된 사실'만 참고로 돌려준다(근거가 있는 부분이 답에서 빠지거나 부정되는 것을 막는다)
        if partial_ok:
            facts_only = Plan(
                "lookup",
                list(models),
                [c for c in clauses if not c.aux],
                "NONE",
                dropped=dropped,
                uncovered=unc,
                unaccounted=unacc,
                asked=sorted(asked),
                partial=True,
            )
            for c in facts_only.clauses:
                c.cmps, c.negate = [], False  # 판정 조건은 쓰지 않는다(값만 보여 준다)
            return facts_only, {**info, "reason": "partial_facts"}
        return None, {**info, "reason": "partial_condition"}
    plan = Plan(
        kind,
        list(models),
        clauses,
        op,
        dropped=dropped,
        uncovered=unc,
        unaccounted=unacc,
        asked=sorted(asked),
    )
    return plan, info


def _cell_state(cells: list[Cell], clause: Clause) -> tuple[str, list[Cell], str]:
    if not cells:
        return UNKNOWN, [], "no_cell"
    live = [c for c in cells if not c.dash]
    if not live:
        return UNKNOWN, cells, "dash"
    if clause.qualifier:
        q = [c for c in live if c.has(clause.qualifier)]
        if not q:
            return UNKNOWN, live, f"qualifier_missing:{clause.qualifier}"
        live = q
    if clause.terms:
        got = [c for c in live if all(c.has(t) for t in clause.terms)]
        if not got:
            if compact(clause.key[0]) in FUNCTION_LISTS:
                # 제품 '기능' 칸은 대표 기능을 적은 것이라 모든 기능을 나열했다고 가정하지 않는다 → 목록 미기재만으로는 FALSE 가 아니다(UNKNOWN).
                # 같은 기능을 묻는 구역 칸이 '-' 로 표기된 경우에만 evaluate 가 두 근거를 합쳐 '없음' 으로 결론한다.
                return UNKNOWN, live, "function_list_excludes:" + "/".join(clause.terms)
            return UNKNOWN, live, "term_not_listed:" + "/".join(clause.terms)
        live = got
    if (
        clause.cmps
    ):  # 수치 조건: 같은 차원의 값만 환산해 비교, 값이 여럿이고 서로 다른 결론이면 판단하지 않는다
        verdicts = []
        for c in live:
            sts = [judge(t, c.value) for t in clause.cmps]
            if any(st == FALSE for st, _ in sts):
                verdicts.append((FALSE, c, sts[0][1]))
            elif all(st == TRUE for st, _ in sts):
                verdicts.append((TRUE, c, sts[0][1]))
            else:
                bad = next(w for st, w in sts if st == UNKNOWN)
                verdicts.append((UNKNOWN, c, bad))
        trues = [c for st, c, _ in verdicts if st == TRUE]
        if trues:
            return TRUE, trues, "stated"
        if all(st == FALSE for st, _, _ in verdicts):
            return FALSE, live, verdicts[0][2]
        return UNKNOWN, live, verdicts[0][2]
    return TRUE, live, "stated"


def _and3(vals: list[str]) -> str:
    if FALSE in vals:
        return FALSE
    return TRUE if all(v == TRUE for v in vals) else UNKNOWN


def _or3(vals: list[str]) -> str:
    if TRUE in vals:
        return TRUE
    return FALSE if all(v == FALSE for v in vals) else UNKNOWN


def _neg(v: str) -> str:
    return FALSE if v == TRUE else TRUE if v == FALSE else UNKNOWN


def _num(s: str) -> tuple[float, str] | None:
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(kg|dB\(A\)|ipm|ppm|cpm|매|초|페이지|mm|dpi|%|W|MB)?", s)
    if not m:
        return None
    return float(m.group(1).replace(",", "")), (m.group(2) or "")


def evaluate(plan: Plan, store: FactStore) -> Verdict:
    rows: list[dict] = []
    chunk_ids: list[str] = []
    state: dict[tuple[str, int], tuple[str, list[Cell], str]] = {}
    for m in plan.models:
        for i, cl in enumerate(plan.clauses):
            state[(m, i)] = _cell_state(store.find(m, cl), cl)
    # 제품 '기능' 목록은 모든 기능을 나열한 칸이라고 가정하지 않는다. 목록 미기재를 '없음(FALSE)' 의 근거로 쓰는 것은 다음을 모두 만족할 때만이다:
    #  ① 같은 목록에 그 기능을 싣는 모델이 저장소에 있다(= 목록이 그 기능의 유무를 구분하는 항목이다. 어느 모델도 싣지 않은 기능이면 미기재가 의미 없다)
    #  ② 이 모델의 짝지어진 구역 요구(예: 팩스 기능 구역)가 값이 아니다('-' 표기이거나 칸이 없음 — 값이 있으면 그 값이 우선)
    # 짝은 명시적 link 로만 찾는다(바로 앞 절이라는 위치 가정 없음). '-' 표기를 근거로 말하는 것은 실제로 '-' 인 경우뿐이다(why 에 구분해 담는다).
    for i, cl in enumerate(plan.clauses):
        if cl.aux and cl.link is not None and compact(cl.key[0]) in FUNCTION_LISTS:
            j = next((k for k, c in enumerate(plan.clauses) if c is cl.link), None)
            if j is None or not all(store.function_list_has(t) for t in cl.terms):
                continue
            for m in plan.models:
                aux_st, sec_st = state[(m, i)], state[(m, j)]
                if (
                    aux_st[0] == UNKNOWN
                    and aux_st[2].startswith("function_list_excludes")
                    and sec_st[0] == UNKNOWN
                    and sec_st[2] in ("dash", "no_cell")
                ):
                    state[(m, j)] = (FALSE, aux_st[1], f"function_list_excludes+{sec_st[2]}")
    for m in plan.models:
        for i, _cl in enumerate(plan.clauses):
            st = state[(m, i)]
            rows.append({"model": m, "clause": i, "state": st[0], "cells": st[1], "why": st[2]})
            for c in st[1]:
                for cid in c.chunk_ids:
                    if cid not in chunk_ids:
                        chunk_ids.append(cid)
    result: dict = {}
    if plan.kind == "filter":
        per = {}
        for m in plan.models:
            vals = [
                _neg(state[(m, i)][0]) if c.negate else state[(m, i)][0]
                for i, c in enumerate(plan.clauses)
                if not c.aux
            ]
            per[m] = _or3(vals) if plan.op == "OR" else _and3(vals)
        result = {"per_model": per}
    elif plan.kind == "compare":
        result = _compare(plan, store, state)
    return Verdict(plan, rows, result, chunk_ids)


_ASKED_DIM = {"weight": "mass", "noise": "noise", "resolution": "dpi", "life": "pages"}


def _comparable(texts: list[str], asked: list[str]) -> list[float] | None:
    """값 문자열들에서 같은 차원의 수치를 골라 기준 단위로 환산해 돌려준다(차원이 하나로 정해지지 않거나 한 칸에 서로 다른 값이 여럿이면 None)."""
    per_cell = []
    for t in texts:
        dims: dict[str, list[tuple[float, str]]] = {}
        for d in BASE_UNIT:
            vs = values_in_dim(t, d)
            if vs:
                dims[d] = vs
        per_cell.append(dims)
    common = set.intersection(*(set(d) for d in per_cell)) if per_cell else set()
    if len(common) > 1:  # 한 칸에 여러 차원(예: 크기 mm 와 무게 kg) — 질문이 묻는 차원으로만 고른다
        want = {_ASKED_DIM[a] for a in asked if a in _ASKED_DIM} & common
        common = want if len(want) == 1 else set()
    if len(common) != 1:
        return None
    dim = next(iter(common))
    out: list[float] = []
    for dims in per_cell:
        vals = {round(convert(v, u, BASE_UNIT[dim]) or 0.0, 9) for v, u in dims[dim]}
        if len(vals) != 1:
            return None
        out.append(next(iter(vals)))
    return out


def _unit_dim(u: str) -> str:
    return UNITS.get(canon(u) or "", (u, 1.0))[
        0
    ]  # 환산 가능한 단위는 차원(kg·g → mass)으로 같게 본다


def _sig(c: Cell) -> tuple:
    return (tuple(c.modes[:1]), tuple(c.standards[:1]), tuple(_unit_dim(u) for u in c.unit[:1]))


def _compare(plan: Plan, store: FactStore, state) -> dict:
    """같은 항목을 모델 간에(모델이 여럿) 또는 한 모델의 여러 항목끼리(모델이 하나) 비교한다."""
    out: dict = {"op": plan.op, "items": []}
    main = [(i, c) for i, c in enumerate(plan.clauses) if not c.aux]
    if len(plan.models) == 1 and len(main) >= 2:
        m = plan.models[0]
        vals = [(plan.clauses[i].key[0], *state[(m, i)][:2]) for i, _ in main]
        label = " vs ".join(n for n, _, _ in vals)
        if any(st != TRUE for _, st, _ in vals):
            out["items"].append({"label": label, "result": UNKNOWN, "why": "일부 항목 값 미기재"})
        else:
            conv = _comparable([cells[0].value for _, _, cells in vals], plan.asked)
            nums = (
                [(vals[k][0], (v, "")) for k, v in enumerate(conv)]
                if conv is not None
                else [(n, _num(cells[0].value)) for n, _, cells in vals]
            )
            if any(x is None for _, x in nums) or len({x[1] for _, x in nums if x}) > 1:
                out["items"].append(
                    {"label": label, "result": UNKNOWN, "why": "수치·단위가 달라 비교 불가"}
                )
            else:
                fn = max if plan.op == "MAX" else min
                best = fn(x[0] for _, x in nums if x)
                win = [n for n, x in nums if x and x[0] == best]
                if plan.op == "EQ":
                    same = len({x[0] for _, x in nums if x}) == 1
                    out["items"].append(
                        {
                            "label": label,
                            "result": TRUE if same else FALSE,
                            "why": "기재된 수치 비교",
                        }
                    )
                else:
                    out["items"].append(
                        {"label": label, "result": TRUE, "winners": win, "why": "수치 비교"}
                    )
        return out
    for i, cl in main:
        vals = [(m, *state[(m, i)][:2]) for m in plan.models]
        label = cl.key[0]
        if any(st != TRUE for _, st, _ in vals):
            out["items"].append({"label": label, "result": UNKNOWN, "why": "일부 모델 값 미기재"})
            continue
        if (
            len({_sig(cells[0]) for _, _, cells in vals}) > 1
        ):  # 같은 측정 조건(모드·기준·단위)끼리만 비교한다
            out["items"].append(
                {
                    "label": label,
                    "result": UNKNOWN,
                    "why": "측정 모드·기준·단위가 달라 직접 비교 불가",
                }
            )
            continue
        if plan.op == "EQ":
            same = len({compact(cells[0].value) for _, _, cells in vals}) == 1
            out["items"].append(
                {"label": label, "result": TRUE if same else FALSE, "why": "기재된 값 문자열 비교"}
            )
            continue
        conv = _comparable([cells[0].value for _, _, cells in vals], plan.asked)
        nums = (
            [(vals[k][0], (v, "")) for k, v in enumerate(conv)]
            if conv is not None
            else [(m, _num(cells[0].value)) for m, _, cells in vals]
        )
        if any(x is None for _, x in nums) or len({x[1] for _, x in nums if x}) > 1:
            out["items"].append({"label": label, "result": UNKNOWN, "why": "수치·단위 해석 불가"})
            continue
        best = (max if plan.op == "MAX" else min)(x[0] for _, x in nums if x)
        out["items"].append(
            {
                "label": label,
                "result": TRUE,
                "winners": [m for m, x in nums if x and x[0] == best],
                "why": "수치 비교",
            }
        )
    return out


def _short(s: str, n: int = 110) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def render(v: Verdict, numbers: dict[str, int]) -> str:
    """생성 모델에 전달할 [결정론 판단] 블록. 값·조건·출처·미확인 조건을 포함하고 새 사실을 만들지 않는다."""
    p = v.plan
    names = []
    for c in p.clauses:
        names.append(c.key[0] if c.kind == "section" else c.key[0])
    head = (
        "부분 참고 사실"
        if p.partial
        else {
            "filter": "모델 조건 판정",
            "lookup": "모델별 항목 조회",
            "compare": "모델 간 비교",
        }[p.kind]
    )
    lines = [
        f"[결정론 판단] 저장된 관계 사실에서 코드로 계산한 결과입니다({head}, 항목: {', '.join(names)}). 값·출처는 근거에 있는 그대로이며, 아래에 없는 내용을 추가하지 말고 '미확인' 은 자료에 기재되지 않았다고 답하세요. 답변은 모델·항목·값(단위·측정 조건 포함)·결론이 이어지는 자연어 문장으로 쓰고 값만 나열하지 마세요. 확인된 항목은 그 값으로 답하고, 근거가 없는 항목만 '자료에 기재되지 않음'으로 구분하세요(일부가 미확인이라고 전체를 거부하지 마세요). '확인됨' 으로 표시된 값은 자료에 있는 사실이므로 '없다·확인되지 않는다'고 부정하지 마세요.",
    ]
    if p.partial:
        lines.append(
            "- ※ 이 블록은 질문 전체에 대한 판단이 아니라, 질문이 묻는 항목 중 코드가 이해한 일부의 확인된 사실만 가져온 참고입니다. 이것만으로 질문 전체의 답이나 결론(있다/없다/가장 ~하다)을 정하지 말고, 질문의 나머지 요구는 근거 원문에서 빠짐없이 답하세요."
        )
    for r in v.rows:
        cl = p.clauses[r["clause"]]
        label = cl.key[0] + (f"[{'+'.join(cl.terms)}]" if cl.terms else "")
        if cl.qualifier:
            label += f"({cl.qualifier})"
        if cl.cmps:
            label += "[" + ", ".join(t.text for t in cl.cmps) + "]"
        if cl.negate:
            label += "(없음을 묻는 조건)"
        if r["state"] == TRUE:
            c0 = r["cells"][0]
            ref = ",".join(f"[{numbers[x]}]" for x in c0.chunk_ids if x in numbers)
            foot = "; ".join(_short(t, 60) for t in list(c0.footnotes.values())[:1])
            cond = (
                f" 조건={'/'.join(c0.modes + c0.standards)}" if (c0.modes or c0.standards) else ""
            )
            many = cl.kind == "section" or len({c.attr for c in r["cells"]}) > 1
            txt = " | ".join(
                (f"{c.attr_raw}={_short(c.value, 50)}" if many else _short(c.value))
                for c in r["cells"][:2]
            )
            lines.append(
                f"- {r['model']} {label}: 확인됨 → {txt}{cond}{(' 각주=' + foot) if foot else ''}{(' 근거 ' + ref) if ref else ''}"
            )
        elif r["state"] == FALSE and r["why"].startswith("function_list_excludes+"):
            got = "; ".join(_short(c.value, 60) for c in r["cells"][:1])
            basis = (
                "표에 '-' 로 표기되어 있고 제품 기능 목록에도 포함되지 않음(두 근거 일치)"
                if r["why"].endswith("+dash")
                else f"제품 기능 목록({got})에 포함되지 않고 해당 구역 표에도 이 모델의 값이 없음(같은 목록에 이 기능을 싣는 모델이 있어 목록이 유무를 구분함)"
            )
            lines.append(
                f"- {r['model']} {label}: 해당 기능 없음 → {basis}. 이 모델에는 해당 기능이 없다고 답할 수 있음"
            )
        elif r["state"] == FALSE:  # 수치 조건 불충족 등 기재된 값끼리의 비교 결과
            got = "; ".join(_short(c.value, 70) for c in r["cells"][:2])
            lines.append(
                f"- {r['model']} {label}: 조건 불충족 → 기재된 값 {got} ({r['why'].replace('numeric:', '비교한 값 ')})"
            )
        else:
            why = r["why"]
            if why == "dash":
                msg = "표에 '-' 로만 표기됨(지원 여부를 단정하지 않음)"
            elif why == "no_cell":
                msg = "해당 항목 칸이 자료에 없음(미확인)"
            elif why.startswith("function_list_excludes"):
                got = "; ".join(_short(c.value, 60) for c in r["cells"][:1])
                msg = f"제품 기능 목록({got})에 해당 기능이 적혀 있지 않음. 이 목록은 모든 기능을 나열한 것이 아니므로 이것만으로 '없다'고 단정하지 말고, 자료에 기재된 사실만 답하세요"
            elif why.startswith("qualifier_missing"):
                got = "; ".join(_short(c.value, 60) for c in r["cells"][:1])
                msg = f"요청한 조건({why.split(':')[1]}) 값이 자료에 기재되지 않음(미확인). 기재된 값: {got}"
            elif why.startswith(("no_value_in_dimension", "ambiguous_values")):
                got = "; ".join(_short(c.value, 70) for c in r["cells"][:1])
                msg = f"수치 조건과 같은 종류의 값이 없거나 하나로 정해지지 않아 비교할 수 없음({why}). 기재된 값: {got}"
            else:
                got = "; ".join(_short(c.value, 70) for c in r["cells"][:1])
                msg = f"요청한 용어({why.split(':')[1]})가 기재된 값에 없음(미기재, 미지원으로 단정 금지). 기재된 값: {got}"
            lines.append(f"- {r['model']} {label}: 미확인 → {msg}")
    if p.dropped or p.uncovered or p.unaccounted:
        lines.append(
            "- ※ 질문이 함께 묻는 요구사항("
            + ", ".join(p.dropped + p.uncovered + p.unaccounted)
            + ")은 위 판단에 포함되지 않았습니다. 그 부분은 근거 원문에서 답하세요."
        )
    if p.kind == "filter":
        per = v.result["per_model"]
        lab = {
            TRUE: "조건 충족 확인" + ("(해당 기능이 없는 모델)" if p.op == "NOT" else ""),
            FALSE: "조건 불충족 확인",
            UNKNOWN: "확정 불가(미기재 또는 '-')",
        }
        lines.append(f"- 판정({p.op}): " + "; ".join(f"{m}={lab[s]}" for m, s in per.items()))
        lines.append(
            "- 답변 지침: 질문한 모든 모델에 대해 각각 결과(조건 충족·불충족·미확인)를 그 값·근거와 함께 한 문장씩 쓰세요. 조건에 해당하지 않는 모델과 확인된 값도 빠뜨리지 마세요."
        )
    elif p.kind == "compare":
        for it in v.result["items"]:
            cl = it["label"]
            if it["result"] == UNKNOWN:
                lines.append(f"- 비교({cl}): 확정 불가 — {it['why']}")
            elif p.op == "EQ":
                lines.append(
                    f"- 비교({cl}): {'같음' if it['result'] == TRUE else '다름'} ({it['why']})"
                )
            else:
                lines.append(f"- 비교({cl}): {', '.join(it['winners'])} ({it['why']})")
    return NL + NL + NL.join(lines)
