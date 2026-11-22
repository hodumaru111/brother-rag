"""[역할 A] M9: DEV 평가셋 gold_evidence ↔ 원본 PDF 자동 대조 (읽기 전용 검사기).

평가셋의 `gold_evidence`(문서 + PDF 쪽)가 실제 PDF 와 연결되는지, 그 쪽의 텍스트에 `key_facts`
의 값(숫자·단위·모델명)과 설명 문구가 있는지를 **후보 수준**으로 확인한다.

이 도구가 하지 않는 것
- 정답을 확정하거나 고치지 않는다. `NO_MATCH` 는 "자동 텍스트 비교에서 못 찾음"일 뿐 정답 오류가
  아니다. 표·그림·의미 해석이 필요한 경우는 `UNVERIFIED` 로 남기고 사람이 원문으로 확인한다.
- 평가셋·PDF·청크를 수정하지 않는다 (PDF 는 읽기만 하고, 끝난 뒤 해시를 다시 확인한다).
- 청크 파일 검사는 하지 않는다 (`scripts/verify_handoff.py` 의 역할).
- 문자열 비슷함만으로 부정·예외·모델별 값의 의미가 맞다고 판단하지 않는다. 확인할 수 없으면
  `UNVERIFIED` 이다.

쪽 번호는 **PDF 쪽(1부터)** 이다. 인쇄된 쪽번호가 아니다 (manifest 의 printed_page_offset 참고).

텍스트 정규화는 보수적이다: 유니코드 NFC, 눈에 보이지 않는 문자 제거, 공백 제거(숫자와 숫자
사이의 공백만 하나 남김). 숫자 값이 바뀌는 정규화(NFKC 변환, 대시 통일, 대소문자 변환,
숫자 안에 글자 끼우기)는 하지 않는다. 각주 표시처럼 보이는 1~2자리 숫자가 글자 사이에 끼어
있는 경우만 따로 `gapped` 로 표시하고, 숫자 앞뒤에는 허용하지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from enum import StrEnum
from pathlib import Path
from typing import Any

from brag import models as brag_models
from brag.schemas import EvalItem

DISCLAIMER = (
    "자동 텍스트 비교 결과이며 정답의 옳고 그름을 판정하지 않는다. NO_MATCH 는 정답 오류가 아니고, "
    "표·그림·모델별 값의 대응은 사람이 원문(PDF 쪽)으로 확인해야 한다. B/C 독립 교차 검수를 대체하지 않는다."
)
SCHEMA_VERSION = 1  # JSON 결과의 필드 구성이 바뀌면 올린다 (docs/EVIDENCE_CHECK.md 필드표)
MODEL_MAPPING_NOTE = (
    "MODEL_MAPPING_UNCHECKED: 근거 쪽에 모델 목록이 여러 개라 일치한 값이 target_models 의 것인지는 "
    "확인하지 않았음"
)


class CheckStatus(StrEnum):
    """검사 결과 상태 (실행 상태 `brag.schemas.Status` 와 다른 값이다)."""

    MATCH = "MATCH"  # 명시적으로 일치하는 근거 발견
    PARTIAL = "PARTIAL"  # 일부 근거만 일치 (값·설명 후보는 있으나 문장 단위 일치는 아님 등)
    NO_MATCH = "NO_MATCH"  # 자동 텍스트 비교에서 일치하지 않음 (정답 오류 단정 아님)
    UNVERIFIED = "UNVERIFIED"  # 이미지·표 구조·의미 해석 때문에 판정 불가
    ERROR = "ERROR"  # 파일 또는 처리 오류


S = CheckStatus  # 이 파일 안에서만 쓰는 짧은 이름

# 값이 작을수록 더 좋은 근거
_RANK = {S.MATCH: 0, S.PARTIAL: 1, S.UNVERIFIED: 2, S.NO_MATCH: 3}

# 설명 문구 비교: 쪽 텍스트에서 순서대로 이어지는 3글자 이상 덩어리가 설명의 이 비율 이상을 덮어야 한다.
# 비율은 DEV 결과를 보고 정한 값이 아니라 "10% 이상 어긋나면 같은 문장으로 보지 않는다"는 보수적 기준이다.
KEYWORD_COVERAGE_MIN = 0.9
KEYWORD_MIN_BLOCK = 3
DESC_MIN_CHARS = 3  # 모델명·값을 뺀 설명이 이보다 짧으면 설명 비교를 생략한다
CUE_WINDOW = 8  # 부정·한정 표현을 찾을 때 일치 구간 앞뒤로 더 보는 글자 수
GAP_MIN_CHARS = 6  # 각주 숫자 허용(gapped) 비교는 이 길이 이상의 문장에만 적용
GAP_MAX_INSERT = 4  # gapped 에서 끼어든 글자 수 상한

# 부정·예외·한정 표현. 문장과 일치 구간의 표현 종류가 다르면 같은 뜻이라고 보지 않는다.
_CUES = (
    "않",
    "못",
    "없",
    "금지",
    "마십시오",
    "마세요",
    "불가",
    "아니",
    "말고",
    "이상",
    "이하",
    "미만",
    "초과",
    "이내",
    "제외",
)

# 눈에 보이지 않는 문자: 200B 200C 200D 2060 FEFF 00AD (소스에는 코드 번호로만 적는다)
_INVISIBLE = (0x200B, 0x200C, 0x200D, 0x2060, 0xFEFF, 0x00AD)
_ZERO_WIDTH = dict.fromkeys(_INVISIBLE, None)
_NUM = re.compile(r"(?<![A-Za-z0-9.,])(\d+(?:[.,]\d+)*)(?![0-9])")
_UNIT_LATIN = re.compile(r"\s*([A-Za-z°%µ]+(?:/[A-Za-z]+\d?)?)")
_UNIT_KO_LONG = re.compile(r"\s*(비트|위치|페이지|인치)")
# 한 글자 단위(매 개 장 …)는 숫자에 바로 붙어 있고, 뒤에 이어지는 한글이 없거나 조사·어미일 때만 단위로 본다
# ("250 개요", "2 장치", "3번째" 의 개·장·번은 단위가 아니다)
_UNIT_KO_SHORT = "매개장회번분초줄자"
_AFTER_UNIT_OK = "은는이가을를의에로도와과만입"


# ───────────────────────────── 텍스트 정규화·값 후보 ─────────────────────────────
def normalize_text(text: str) -> str:
    """보수적 정규화. 공백은 없애되 숫자와 숫자 사이의 공백은 하나 남긴다(숫자가 합쳐지지 않게)."""
    cleaned = unicodedata.normalize("NFC", text).translate(_ZERO_WIDTH)
    out: list[str] = []
    for piece in cleaned.split():
        if out and out[-1][-1:].isdigit() and piece[:1].isdigit():
            out.append(" ")
        out.append(piece)
    return "".join(out)


def _boundary_ok(page: str, start: int, end: int, left: bool = True, right: bool = True) -> bool:
    """찾은 구간이 더 큰 숫자의 일부가 아닌지 (4.1 이 14.1 이나 4.15 안에서 찾아지지 않게)."""
    if left and start > 0:
        prev = page[start - 1]
        if prev.isdigit() or (prev in ".," and start > 1 and page[start - 2].isdigit()):
            return False
    if right and end < len(page):
        nxt = page[end]
        if nxt.isdigit() or (nxt in ".," and end + 1 < len(page) and page[end + 1].isdigit()):
            return False
    return True


def _find_exact(page: str, needle: str) -> bool:
    left, right = needle[0].isdigit(), needle[-1].isdigit()
    pos = page.find(needle)
    while pos != -1:
        if _boundary_ok(page, pos, pos + len(needle), left, right):
            return True
        pos = page.find(needle, pos + 1)
    return False


def _find_gapped(page: str, needle: str) -> bool:
    """각주 표시처럼 보이는 1~2자리 숫자가 글자 사이에 끼어 있어도 찾는다.
    숫자 앞뒤나 공백 앞뒤에는 끼우지 않으므로 값은 바뀌지 않는다."""
    if len(needle) < GAP_MIN_CHARS:
        return False
    parts: list[str] = []
    for i, ch in enumerate(needle):
        parts.append(re.escape(ch))
        if i + 1 < len(needle):
            nxt = needle[i + 1]
            if not (ch.isdigit() or ch == " " or nxt.isdigit() or nxt == " "):
                parts.append(r"\d{0,2}")
    left, right = needle[0].isdigit(), needle[-1].isdigit()
    for m in re.finditer("".join(parts), page):
        inserted = len(m.group(0)) - len(needle)
        if inserted <= GAP_MAX_INSERT and _boundary_ok(page, m.start(), m.end(), left, right):
            return True
    return False


@dataclass(frozen=True)
class ValueToken:
    raw: str  # 숫자 + 붙은 단위 (공백 없이)
    number: str
    unit: str


def _is_hangul(ch: str) -> bool:
    return "가" <= ch <= "힣"


def _mask_models(text: str) -> str:
    """모델명을 같은 길이의 공백으로 바꾼다 (모델명 안의 숫자를 값으로 읽지 않기 위해, 위치는 유지).
    모델명 인식은 공용 `brag.models.extract_models` 가 한다. 그 함수는 같은 모델의 중복 표기를 하나로
    합치므로, 더 찾을 것이 없을 때까지 되풀이해 모든 표기를 가린다."""
    masked = unicodedata.normalize("NFC", text)
    for _ in range(20):
        mentions = brag_models.extract_models(masked)
        if not mentions:
            break
        for mention in sorted(mentions, key=lambda m: -len(m.raw)):
            masked = masked.replace(mention.raw, " " * len(mention.raw))
    return masked


def _iter_values(masked: str) -> Iterator[tuple[int, int, ValueToken]]:
    for m in _NUM.finditer(masked):
        end, unit = m.end(), ""
        for pattern in (_UNIT_LATIN, _UNIT_KO_LONG):
            found = pattern.match(masked, end)
            if found:
                unit, end = found.group(1), found.end()
                break
        else:
            if end < len(masked) and masked[end] in _UNIT_KO_SHORT:
                after = masked[end + 1] if end + 1 < len(masked) else ""
                if not after or not _is_hangul(after) or after in _AFTER_UNIT_OK:
                    unit, end = masked[end], end + 1
        yield m.start(), end, ValueToken(raw=m.group(1) + unit, number=m.group(1), unit=unit)


def model_keys(text: str) -> list[str]:
    """텍스트 속 모델 언급의 키 목록 (순서 유지, 중복 없음). 인식·정규화는 공용
    `brag.models.extract_models` 가 한다(공백·소문자 표기 포함). 대상 모델은 정식 코드, 범위 밖 모델은
    구분자를 뺀 대문자 표기가 키다 — 대상 모델과 범위 밖 모델을 섞지 않는다."""
    return [
        m.code or re.sub(r"[\s_-]", "", m.raw).upper()
        for m in brag_models.extract_models(unicodedata.normalize("NFC", text))
    ]


def extract_values(text: str) -> list[ValueToken]:
    """숫자(+붙은 단위) 후보. 모델명 안의 숫자는 제외한다."""
    tokens: list[ValueToken] = []
    for _, _, token in _iter_values(_mask_models(text)):
        if token not in tokens:
            tokens.append(token)
    return tokens


def description_of(text: str) -> str:
    """모델명과 값(숫자+단위)을 뺀 설명 부분 (정규화됨)."""
    masked = _mask_models(text)
    chars = list(masked)
    for start, end, _ in _iter_values(masked):
        chars[start:end] = " " * (end - start)
    return normalize_text("".join(chars))


def _value_in_page(token: ValueToken, page_norm: str) -> bool:
    for m in re.finditer(re.escape(token.raw), page_norm):
        if not _boundary_ok(page_norm, m.start(), m.end(), left=True, right=not token.unit):
            continue
        if not token.unit and m.start() > 0:
            prev = page_norm[m.start() - 1]
            if (
                prev.isascii() and prev.isalpha()
            ):  # WPA2 의 2 처럼 단위 없는 숫자가 글자에 붙은 경우
                continue
        return True
    return False


def _cues(text: str) -> frozenset[str]:
    return frozenset(cue for cue in _CUES if cue in text)


def ordered_coverage(page_norm: str, desc: str) -> tuple[float, str]:
    """설명이 쪽 텍스트에서 **순서대로** 이어지는 3글자 이상 덩어리로 얼마나 덮이는지와, 그 구간 주변 텍스트.
    순서가 뒤바뀐 문장은 덮이는 비율이 낮아진다."""
    blocks = [
        b
        for b in SequenceMatcher(None, page_norm, desc, autojunk=False).get_matching_blocks()
        if b.size >= KEYWORD_MIN_BLOCK
    ]
    if not blocks:
        return 0.0, ""
    start = max(0, blocks[0].a - CUE_WINDOW)
    end = blocks[-1].a + blocks[-1].size + CUE_WINDOW
    return sum(b.size for b in blocks) / len(desc), page_norm[start:end]


# ───────────────────────────── 결과 자료형 ─────────────────────────────
@dataclass
class FactResult:
    fact: str
    status: CheckStatus
    kind: str  # exact / gapped / values / keywords / table_model_association ...
    detail: str = ""
    found_values: list[str] = field(default_factory=list)
    missing_values: list[str] = field(default_factory=list)
    models_found: list[str] = field(default_factory=list)
    models_missing: list[str] = field(default_factory=list)


@dataclass
class PageResult:
    document_id: str
    page: int
    status: CheckStatus
    reason: str = ""
    text_chars: int = 0
    table_structure_suspected: bool = False
    facts_total: int = 0  # 이 쪽에서 검사한 key_facts 수
    facts_matched: int = 0  # 그중 이 쪽에서 문장이 그대로 일치(MATCH)한 수
    facts: list[FactResult] = field(default_factory=list)


@dataclass
class ItemResult:
    qid: str
    category: str
    answerable: bool
    status: CheckStatus
    reason: str = ""
    checked: bool = True
    facts_total: int = 0
    facts_matched: int = 0  # 모든 근거 쪽을 통틀어 MATCH 가 된 key_facts 수
    model_mapping_unchecked: bool = False  # 모델 목록이 여러 개인 쪽을 인용 → 값의 모델 대응 미확인
    pages: list[PageResult] = field(default_factory=list)
    fact_best: list[dict[str, str]] = field(
        default_factory=list
    )  # [{fact, status}] (key_facts 순서, 중복 포함)
    answer_values: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class DocumentStatus:
    document_id: str
    file_name: str
    ok: bool
    reason: str = ""
    pdf_pages: int | None = None
    manifest_pages: int | None = None
    sha256_ok: bool | None = None
    size_ok: bool | None = None


@dataclass
class Report:
    inputs: dict[str, str]
    documents: list[DocumentStatus]
    items: list[ItemResult]
    errors: list[str] = field(default_factory=list)  # 도구 수준 오류 (PDF 변경 감지 등)
    disclaimer: str = DISCLAIMER

    def summary(self) -> dict[str, Any]:
        items = Counter(i.status.value for i in self.items)
        pages = Counter(p.status.value for i in self.items for p in i.pages)
        unchecked = [i for i in self.items if i.model_mapping_unchecked]
        return {
            "items": {s.value: items.get(s.value, 0) for s in CheckStatus},
            "pages": {s.value: pages.get(s.value, 0) for s in CheckStatus},
            "items_total": len(self.items),
            "items_without_gold_evidence": sum(1 for i in self.items if not i.checked),
            "items_model_mapping_unchecked": len(unchecked),
            "match_items_model_mapping_unchecked": sum(
                1 for i in unchecked if i.status == CheckStatus.MATCH
            ),
            "documents_error": sum(1 for d in self.documents if not d.ok),
            "tool_errors": len(self.errors),
        }

    def has_error(self) -> bool:
        """문서(PDF) 검사 실패는 평가셋이 그 문서를 참조하지 않아도 오류다."""
        return (
            bool(self.errors)
            or any(not d.ok for d in self.documents)
            or any(i.status == CheckStatus.ERROR for i in self.items)
        )

    def to_dict(self) -> dict[str, Any]:
        data = {"schema_version": SCHEMA_VERSION, **asdict(self)}
        data["summary"] = self.summary()
        return json.loads(json.dumps(data, ensure_ascii=False, default=str))


# ───────────────────────────── PDF 접근 (읽기 전용) ─────────────────────────────
def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _import_pymupdf():
    try:
        import pymupdf
    except ImportError as exc:  # pragma: no cover - 설치 환경에 따라 다름
        raise RuntimeError("pymupdf 가 필요합니다: pip install -e .[ingest]") from exc
    return pymupdf


def _model_group_count(raw: str) -> int:
    """쪽에 나온 서로 다른 모델 목록(그룹) 수. 모델 인식은 공용 함수(`model_keys`)가 하고, 여기서는
    줄 끝이 "/" 라서 다음 줄로 이어지는 목록을 한 줄로 잇기만 한다. 한 줄의 모델 키 집합이 한 그룹이다."""
    logical: list[str] = []
    buffer = ""
    for line in raw.split(chr(10)):  # 줄바꿈(LF)
        buffer += line
        if line.rstrip().endswith("/"):
            continue
        logical.append(buffer)
        buffer = ""
    if buffer:
        logical.append(buffer)
    groups = {frozenset(model_keys(line)) for line in logical}
    groups.discard(frozenset())
    return len(groups)


@dataclass
class PageText:
    raw: str
    norm: str
    groups: int  # 쪽에 나온 서로 다른 모델 목록(그룹)의 수
    models: frozenset[str] = frozenset()  # 쪽에 나온 모델 키 (`model_keys`)

    @classmethod
    def build(cls, raw: str) -> PageText:
        return cls(
            raw=raw,
            norm=normalize_text(raw),
            groups=_model_group_count(raw),
            models=frozenset(model_keys(raw)),
        )

    @property
    def table_structure_suspected(self) -> bool:
        # 서로 다른 모델 목록이 둘 이상이면 값이 어느 모델의 것인지 텍스트만으로는 알 수 없다
        return self.groups >= 2


class PdfPages:
    """문서별로 PDF 를 한 번만 열어 쪽 텍스트를 읽는다 (읽기 전용)."""

    def __init__(self) -> None:
        self._open: dict[str, Any] = {}
        self._cache: dict[tuple[str, int], PageText] = {}

    def open(self, document_id: str, path: Path) -> None:
        if document_id not in self._open:
            self._open[document_id] = _import_pymupdf().open(path)

    def page_count(self, document_id: str) -> int:
        return len(self._open[document_id])

    def text(self, document_id: str, page: int) -> PageText:
        key = (document_id, page)
        if key not in self._cache:
            self._cache[key] = PageText.build(self._open[document_id][page - 1].get_text("text"))
        return self._cache[key]

    def close(self) -> None:
        for doc in self._open.values():
            doc.close()
        self._open.clear()


# ───────────────────────────── 문서(PDF) 검사 ─────────────────────────────
def check_document(doc: dict[str, Any], raw_dir: Path, pdfs: PdfPages) -> DocumentStatus:
    status = DocumentStatus(
        document_id=str(doc.get("document_id", "?")),
        file_name=str(doc.get("file_name", "")),
        ok=False,
        manifest_pages=doc.get("pages"),
    )
    path = raw_dir / status.file_name
    if not status.file_name or not path.is_file():
        status.reason = (
            f"PDF_MISSING: {status.file_name or '(file_name 없음)'}"  # 경로는 적지 않는다
        )
        return status
    status.size_ok = path.stat().st_size == doc.get("size_bytes")
    status.sha256_ok = sha256_of(path) == doc.get("sha256")
    if not status.sha256_ok:
        status.reason = "PDF_SHA_MISMATCH: manifest 의 SHA-256 과 다름 (다른 판본일 수 있음)"
        return status
    if not status.size_ok:
        status.reason = "PDF_SIZE_MISMATCH: manifest 의 파일 크기와 다름"
        return status
    try:
        pdfs.open(status.document_id, path)
    except Exception as exc:  # noqa: BLE001 - 손상된 PDF 등
        status.reason = f"PDF_OPEN_FAILED: {type(exc).__name__}"
        return status
    status.pdf_pages = pdfs.page_count(status.document_id)
    if status.pdf_pages != status.manifest_pages:
        status.reason = (
            f"PAGE_COUNT_MISMATCH: manifest {status.manifest_pages}쪽, PDF {status.pdf_pages}쪽"
        )
        return status
    status.ok = True
    return status


# ───────────────────────────── 사실(key_fact) 대조 ─────────────────────────────
def evaluate_fact(fact: str, page: PageText) -> FactResult:
    """한 쪽에서 key_fact 하나를 대조한다.

    문장이 그대로(공백·줄바꿈·각주 숫자 차이만 빼고) 있으면 MATCH. 그렇지 않으면 문장을
    모델명 / 값(숫자+단위) / 설명으로 나누어 각각 확인하고, 설명이 확인되지 않으면 모델명이나
    값이 쪽에 있다는 사실만으로 근거를 확인한 것으로 보지 않는다.
    """
    nf = normalize_text(fact)
    if not nf:
        return FactResult(fact, S.UNVERIFIED, "empty", "빈 key_fact")
    models = model_keys(fact)
    values = extract_values(fact)
    desc = description_of(fact)
    if (
        models and not values and not desc
    ):  # 모델명만 있는 문장: 모델명이 나온다고 내용이 일치하는 것은 아니다
        present = [m for m in models if m in page.models]
        return FactResult(
            fact,
            S.UNVERIFIED if present else S.NO_MATCH,
            "models_only",
            "모델명만 있어 내용을 비교할 수 없음",
            models_found=present,
            models_missing=[m for m in models if m not in present],
        )
    if _find_exact(page.norm, nf):
        return FactResult(fact, S.MATCH, "exact", "공백·줄바꿈 차이를 빼면 문장이 그대로 있음")
    if _find_gapped(page.norm, nf):
        return FactResult(
            fact, S.MATCH, "gapped", "각주 표시로 보이는 숫자가 글자 사이에 낀 것 외에는 일치"
        )

    found = [v.raw for v in values if _value_in_page(v, page.norm)]
    missing = [v.raw for v in values if v.raw not in found]
    models_found = [m for m in models if m in page.models]
    models_missing = [m for m in models if m not in page.models]
    base = {
        "found_values": found,
        "missing_values": missing,
        "models_found": models_found,
        "models_missing": models_missing,
    }

    if values and not found:
        return FactResult(fact, S.NO_MATCH, "values", "숫자·단위 값 후보가 이 쪽에 없음", **base)

    # 설명 부분 확인 (순서를 보는 비교 + 부정·한정 표현 종류 확인)
    desc_state, desc_detail = "none", ""
    if len(desc) >= DESC_MIN_CHARS:
        coverage, window = ordered_coverage(page.norm, desc)
        if coverage < KEYWORD_COVERAGE_MIN:
            desc_state = "absent"
            desc_detail = f"설명 문구가 순서대로 이어지는 비율 {coverage:.0%} (기준 {KEYWORD_COVERAGE_MIN:.0%})"
        elif _cues(desc) != _cues(window):
            desc_state = "cue_mismatch"
            desc_detail = (
                f"부정·한정 표현이 다름 (문장 {sorted(_cues(desc))}, 원문 {sorted(_cues(window))})"
            )
        else:
            desc_state = "ok"
            desc_detail = f"설명이 순서대로 {coverage:.0%} 겹침 (의미 일치는 사람이 확인)"

    if not values and not models and desc_state == "none":
        return FactResult(fact, S.UNVERIFIED, "too_short", "비교하기에는 너무 짧은 문장")

    if not values:
        if not models:  # 설명만 있는 문장
            if desc_state == "ok":
                return FactResult(fact, S.PARTIAL, "keywords", desc_detail, **base)
            if desc_state == "cue_mismatch":
                return FactResult(fact, S.UNVERIFIED, "negation_or_limit", desc_detail, **base)
            return FactResult(fact, S.NO_MATCH, "keywords", desc_detail, **base)
        # 모델명이 있는 문장: 모델명이 쪽에 있다는 것만으로는 내용이 일치한다고 볼 수 없다
        if desc_state == "none":
            status = S.UNVERIFIED if models_found else S.NO_MATCH
            return FactResult(
                fact, status, "models_only", "모델명만 있어 내용을 비교할 수 없음", **base
            )
        if desc_state == "absent":
            if models_found:
                return FactResult(
                    fact,
                    S.UNVERIFIED,
                    "model_name_only",
                    f"모델명은 쪽에 있으나 설명 내용이 확인되지 않음 ({desc_detail})",
                    **base,
                )
            return FactResult(fact, S.NO_MATCH, "keywords", desc_detail, **base)
        if desc_state == "cue_mismatch":
            return FactResult(fact, S.UNVERIFIED, "negation_or_limit", desc_detail, **base)
    else:  # 값이 하나 이상 있음
        if desc_state == "absent":
            return FactResult(
                fact,
                S.UNVERIFIED,
                "values_without_description",
                f"값은 있으나 설명 문구가 확인되지 않음 ({desc_detail})",
                **base,
            )
        if desc_state == "cue_mismatch":
            return FactResult(fact, S.UNVERIFIED, "negation_or_limit", desc_detail, **base)

    if models_found and page.table_structure_suspected:
        return FactResult(
            fact,
            S.UNVERIFIED,
            "table_model_association",
            "쪽에 모델 목록이 여러 개(표 구조)라 내용이 어느 모델의 것인지 자동으로 확인할 수 없음",
            **base,
        )
    notes = []
    if missing:
        notes.append(f"일부 값이 없음: {', '.join(missing)}")
    if models_missing:
        notes.append(f"모델명이 이 쪽에 없음: {', '.join(models_missing)}")
    if desc_detail:
        notes.append(desc_detail)
    detail = "; ".join(notes) or "값 후보는 있으나 문장 단위로는 일치하지 않음"
    return FactResult(fact, S.PARTIAL, "values", detail, **base)


def _page_status(facts: list[FactResult]) -> CheckStatus:
    """쪽 판정: **모든** key_fact 가 이 쪽에서 MATCH 일 때만 MATCH. 일부만 일치하면 PARTIAL."""
    if not facts:
        return S.UNVERIFIED
    statuses = {f.status for f in facts}
    if statuses == {S.MATCH}:
        return S.MATCH
    if statuses & {S.MATCH, S.PARTIAL}:
        return S.PARTIAL
    if S.UNVERIFIED in statuses:
        return S.UNVERIFIED
    return S.NO_MATCH


def _item_status(best: Iterable[CheckStatus]) -> CheckStatus:
    """문항 판정: key_fact 마다 모든 근거 쪽 중 가장 좋은 결과를 모아 정한다 (쪽 판정과 별개)."""
    best = list(best)
    if not best:
        return S.UNVERIFIED
    if all(s == S.MATCH for s in best):
        return S.MATCH
    if any(s in (S.MATCH, S.PARTIAL) for s in best):
        return S.PARTIAL
    if any(s == S.UNVERIFIED for s in best):
        return S.UNVERIFIED
    return S.NO_MATCH


# ───────────────────────────── 항목 검사 ─────────────────────────────
def _check_page(
    document_id: str, page: int, docs: dict[str, DocumentStatus], pdfs: PdfPages
) -> tuple[PageResult, PageText | None]:
    result = PageResult(document_id=document_id, page=page, status=S.ERROR)
    doc = docs.get(document_id)
    if doc is None:
        result.reason = "UNKNOWN_DOCUMENT: manifest 에 없는 document_id"
    elif not doc.ok:
        result.reason = f"DOCUMENT_ERROR: {doc.reason}"
    elif not 1 <= page <= (doc.pdf_pages or 0):
        result.reason = f"PAGE_OUT_OF_RANGE: PDF 는 1~{doc.pdf_pages}쪽 (요청 {page})"
    else:
        text = pdfs.text(document_id, page)
        result.text_chars = len(text.norm)
        result.table_structure_suspected = text.table_structure_suspected
        result.status = S.UNVERIFIED  # 사실 대조 뒤에 쪽 판정으로 갱신된다
        if text.norm:
            return result, text
        result.reason = "NO_TEXT: 텍스트를 추출할 수 없음 (이미지 쪽일 수 있음)"
    return result, None


def check_item(item: EvalItem, docs: dict[str, DocumentStatus], pdfs: PdfPages) -> ItemResult:
    result = ItemResult(
        qid=item.qid,
        category=str(item.category),
        answerable=item.answerable,
        status=S.UNVERIFIED,
    )
    if not item.gold_evidence:
        result.checked = False
        result.reason = (
            "NO_GOLD_EVIDENCE: 근거가 없는 문항이라 대조 대상이 아님 (부재 여부는 자동 확인 불가)"
        )
        return result

    texts: list[tuple[PageResult, PageText]] = []
    seen: set[tuple[str, int]] = set()
    for ev in item.gold_evidence:
        if (ev.document_id, ev.page) in seen:
            continue
        seen.add((ev.document_id, ev.page))
        page_result, text = _check_page(ev.document_id, ev.page, docs, pdfs)
        result.pages.append(page_result)
        if text is not None:
            texts.append((page_result, text))

    errors = [p for p in result.pages if p.status == S.ERROR]
    if errors:
        result.status = S.ERROR
        result.reason = "; ".join(f"{p.document_id} p{p.page}: {p.reason}" for p in errors)
        return result

    facts = [f for f in item.key_facts if f.strip()]
    best = [S.NO_MATCH] * len(facts)  # key_facts 와 같은 순서 (중복 문장도 하나씩 센다)
    for page_result, text in texts:
        for index, fact in enumerate(facts):
            fact_result = evaluate_fact(fact, text)
            page_result.facts.append(fact_result)
            if _RANK[fact_result.status] < _RANK[best[index]]:
                best[index] = fact_result.status
        page_result.facts_total = len(page_result.facts)
        page_result.facts_matched = sum(1 for f in page_result.facts if f.status == S.MATCH)
        page_result.status = _page_status(page_result.facts)

    result.fact_best = [
        {"fact": fact, "status": status.value} for fact, status in zip(facts, best, strict=True)
    ]
    result.facts_total = len(facts)
    result.facts_matched = sum(1 for s in best if s == S.MATCH)
    result.model_mapping_unchecked = bool(item.target_models) and any(
        p.table_structure_suspected for p in result.pages
    )
    if not facts:
        result.reason = "NO_KEY_FACTS: key_facts 가 없어 값을 비교할 수 없음"
    elif not texts:
        result.reason = "NO_TEXT: 모든 근거 쪽에서 텍스트를 추출할 수 없음"
    else:
        result.status = _item_status(best)
    if result.model_mapping_unchecked and not result.reason:
        result.reason = MODEL_MAPPING_NOTE

    if item.gold_answer:  # 판정에는 쓰지 않는 참고 정보
        wanted = extract_values(item.gold_answer)
        found = [v.raw for v in wanted if any(_value_in_page(v, t.norm) for _, t in texts)]
        result.answer_values = {
            "found": found,
            "missing": [v.raw for v in wanted if v.raw not in found],
        }
    return result


# ───────────────────────────── 전체 실행 ─────────────────────────────
def load_eval(path: Path) -> list[EvalItem]:
    items: list[EvalItem] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            items.append(EvalItem.model_validate_json(line))
        except ValueError as exc:
            reason = str(exc).splitlines()[0]
            raise ValueError(
                f"{path.name} {number}번째 줄이 EvalItem 형식이 아님: {reason}"
            ) from exc
    return items


def _load_manifest(path: Path) -> list[dict[str, Any]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    documents = data.get("documents") if isinstance(data, dict) else None
    if not isinstance(documents, list) or not all(isinstance(d, dict) for d in documents):
        raise ValueError(f"{path.name} 에 documents 목록(객체 배열)이 없음")
    return documents


def run_check(
    manifest_path: Path,
    raw_dir: Path,
    eval_path: Path,
    qids: Iterable[str] | None = None,
) -> Report:
    entries = _load_manifest(manifest_path)
    items = load_eval(eval_path)
    if qids:
        wanted = set(qids)
        unknown = wanted - {i.qid for i in items}
        if unknown:
            raise ValueError(f"평가셋에 없는 qid: {sorted(unknown)}")
        items = [i for i in items if i.qid in wanted]
    _import_pymupdf()  # 없으면 여기서 분명한 메시지로 중단

    pdfs = PdfPages()
    try:
        documents = [check_document(entry, raw_dir, pdfs) for entry in entries]
        docs = {d.document_id: d for d in documents}
        results = [check_item(item, docs, pdfs) for item in items]
    finally:
        pdfs.close()

    errors: list[str] = []
    for entry, status in zip(entries, documents, strict=True):  # 읽는 동안 PDF 가 바뀌지 않았는지
        if not status.ok:
            continue
        try:
            changed = sha256_of(raw_dir / status.file_name) != entry.get("sha256")
        except (
            OSError
        ):  # 검사 도중 PDF 가 사라졌거나 읽을 수 없게 됨 → 입력 오류가 아니라 데이터 ERROR(1)
            errors.append(f"PDF_UNREADABLE_AFTER_CHECK: {status.file_name}")
            continue
        if changed:
            errors.append(f"PDF_CHANGED_DURING_CHECK: {status.file_name}")

    # 결과(JSON)를 공유해도 개인 PC 경로가 드러나지 않도록 파일·폴더 이름만 남긴다
    inputs = {
        "manifest": manifest_path.name,
        "raw_dir": raw_dir.resolve().name,
        "eval": eval_path.name,
        "eval_sha256": sha256_of(eval_path),
    }
    return Report(inputs=inputs, documents=documents, items=results, errors=errors)


# ───────────────────────────── 사람이 읽는 요약 ─────────────────────────────
def render_text(report: Report, verbose: bool = False) -> str:
    lines: list[str] = ["[1] PDF 문서"]
    for d in report.documents:
        detail = f"{d.pdf_pages}쪽, SHA-256 일치" if d.ok else d.reason
        lines.append(f"  [{'OK ' if d.ok else 'ERR'}] {d.document_id} ({d.file_name}): {detail}")
    lines += ["", "[2] 문항별 결과 (key_facts 를 gold_evidence 쪽 텍스트와 대조)"]
    any_star = False
    for item in report.items:
        if not item.checked:
            lines.append(f"  {item.qid:6} {item.status.value:10} (근거 없는 문항: 대조 대상 아님)")
            continue
        parts = []
        for p in item.pages:
            star = "*" if p.table_structure_suspected else ""
            any_star = any_star or bool(star)
            count = f"({p.facts_matched}/{p.facts_total})" if p.facts_total else ""
            parts.append(f"{p.document_id} p{p.page}={p.status.value}{count}{star}")
        lines.append(
            f"  {item.qid:6} {item.status.value:10} "
            f"[사실 {item.facts_matched}/{item.facts_total} 일치] {', '.join(parts)}"
        )
        if item.reason:
            lines.append(f"         사유: {item.reason}")
        if not verbose:
            continue
        for p in item.pages:
            lines += [
                f"         · p{p.page} [{f.status.value}] {f.fact[:50]} ({f.kind}: {f.detail})"
                for f in p.facts
            ]
        missing = item.answer_values.get("missing")
        if missing:
            lines.append(f"         · gold_answer 값 중 근거 쪽에서 못 찾음: {', '.join(missing)}")
    lines.append("")
    lines.append("  쪽 결과의 (k/n): 그 쪽에서 문장이 그대로 일치한 key_facts 수 / 검사한 수.")
    lines.append(
        "  문항 결과는 key_fact 마다 모든 근거 쪽 중 가장 좋은 결과를 모아 정하므로 쪽 결과와 다를 수 있다."
    )
    if any_star:
        lines.append(
            "  * 표시: 그 쪽에 모델 목록이 여러 개 있어, 일치한 내용이 해당 모델의 것인지는 확인하지 않았음"
        )
    s = report.summary()
    lines += ["", "[3] 요약"]
    counts = ", ".join(f"{k} {v}" for k, v in s["items"].items())
    lines.append(
        f"  문항: {counts} (전체 {s['items_total']}, 근거 없음 {s['items_without_gold_evidence']})"
    )
    lines.append("  쪽  : " + ", ".join(f"{k} {v}" for k, v in s["pages"].items()))
    lines.append(
        f"  모델 대응 미확인: {s['items_model_mapping_unchecked']}문항 "
        f"(그중 MATCH {s['match_items_model_mapping_unchecked']}문항 — 문장은 있으나 모델별 값 대응은 확인하지 않음)"
    )
    lines += [f"  [ERROR] {err}" for err in report.errors]
    if s["documents_error"]:
        lines.append(f"  [ERROR] PDF 문서 검사 실패 {s['documents_error']}건 (위 [1] 참고)")
    lines += ["", "주의: " + report.disclaimer]
    return "\n".join(lines)
