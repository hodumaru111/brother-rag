"""표·각주 쪽 간 연결 sidecar (오프라인 도구). 원문 청크·chunk_id·색인은 읽기만 하고 바꾸지 않는다.

PDF 1쪽 = 청크 1개라서, 쪽 경계에서 표와 각주(또는 표의 연속 행)가 끊기면 청크에서도 연결이 사라진다.
이 모듈은 그 연결을 별도 JSONL(`data/footnote_links.jsonl`)로 기록하고 검증한다.

원칙
- 원문 텍스트를 복제하지 않는다: 위치를 찾는 짧은 앵커(원문 구절)와 각주 본문의 SHA-256 지문만 저장한다.
- 질문·Gold·qid 를 입력으로 쓰지 않는다. 연결은 쪽·각주 번호·원문 구절로만 정의한다.
- 확정할 수 없는 연결은 `REVIEW_REQUIRED` 로 둔다. 자동 탐지(`detect_candidates`)는 항상 REVIEW_REQUIRED 후보다.
- 검색 계층(B)이 이 파일을 쓰는 방법은 `docs/FOOTNOTE_LINKS.md` 참고. 이 모듈은 검색·색인에 연결돼 있지 않다.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 2
RELATION_TYPES = ("footnote_body", "table_continuation")
STATUSES = ("VERIFIED", "TEXT_VERIFIED", "REVIEW_REQUIRED")
MAX_PAGE_GAP = 3
ANCHOR_MIN, ANCHOR_MAX = 8, 90
WINDOW_CAP = 400  # 각주 본문 창 상한(다음 각주 번호/끝 앵커를 못 찾으면 오류로 처리하고 임의로 자르지 않는다)
SPAN_MAX_CHARS, SPAN_MAX_RATIO = 800, 0.8  # 표 연속 구간은 쪽 전체가 아니라 필요한 구간만
DIRECTIONS = ("forward", "bidirectional")

_MODEL_RE = re.compile(r"(?:DCP|HL|MFC)-[A-Z]\d{3,4}[A-Z]{1,4}")
_UNIT_RE = re.compile(
    r"\d[\d.,]*\s?(?:mm|cm|kg|W|dB|매|dpi|MB|GB|%|°C|V|Hz|페이지|위치|비트|gsm|g/m2)"
)
_CHUNK_ID_RE = re.compile(r"^(?P<doc>.+):p(?P<page>\d{4}):(?P<seq>\d{4})$")
_PAGE_NO_TAIL = re.compile(r"\s\d{1,3}$")
_PART_SPLIT = re.compile(r"(?<=[가-힣])\.\s+(?=\()")
_REQUIRED = (
    "schema_version",
    "link_id",
    "document_id",
    "relation_type",
    "source_chunk_id",
    "source_page",
    "target_chunk_id",
    "target_page",
    "source_anchor",
    "target_anchor",
    "target_body_sha256",
    "direction",
    "status",
)


def norm(text: str) -> str:
    """공백 정규화(청크 본문의 줄바꿈·공백 차이를 흡수)."""
    return " ".join(text.split())


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_text_file_lf(path: str | Path) -> str:
    """텍스트 파일 SHA-256(줄바꿈을 LF 로 통일 — Windows 체크아웃의 CRLF 변환에 영향받지 않게)."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def model_codes(text: str) -> list[str]:
    return sorted(set(_MODEL_RE.findall(text)))


def unit_tokens(text: str) -> list[str]:
    return sorted({re.sub(r"\s", "", t) for t in _UNIT_RE.findall(text)})


def footnote_window(
    ntext: str, start: int, marker: str | None, end_anchor: str | None = None
) -> str:
    """각주 본문 전체를 돌려준다: 앵커 시작 ~ (끝 앵커 | 다음 각주 번호). 문장·모델 그룹이 여러 개여도 자르지 않는다.

    끝을 정할 수 없거나 WINDOW_CAP 를 넘으면 ValueError(조용히 일부만 자르지 않는다).
    """
    a, b = footnote_bounds(ntext, start, marker, end_anchor)
    return ntext[a:b]


def _strip_bounds(text: str, a: int, b: int) -> tuple[int, int]:
    """text[a:b] 의 앞뒤 공백을 뺀 경계(str.strip() 과 같은 결과)."""
    seg = text[a:b]
    lead = len(seg) - len(seg.lstrip())
    return a + lead, a + len(seg.rstrip()) if seg.strip() else a


def footnote_bounds(
    ntext: str, start: int, marker: str | None, end_anchor: str | None = None
) -> tuple[int, int]:
    """footnote_window 가 돌려주는 구간의 (시작, 끝) — 정규화 본문 기준. 끝을 못 정하면 ValueError."""
    end: int | None = None
    if end_anchor:
        idx = ntext.find(end_anchor, start + 1)
        end = idx if idx >= 0 else None
    if end is None and marker and marker.isdigit():
        nxt = re.compile(rf"(?:(?<=\s)|^){int(marker) + 1} (?=[가-힣A-Za-z‘'(])")
        m = nxt.search(ntext, start + 3)
        end = m.start() if m else None
    if end is None:
        raise ValueError(
            "각주 본문의 끝을 정할 수 없음(다음 각주 번호 없음) — target_end_anchor 필요"
        )
    if end - start > WINDOW_CAP:
        raise ValueError(f"각주 본문 창이 {WINDOW_CAP}자를 넘음({end - start})")
    return _strip_bounds(ntext, start, end)


def body_parts(window: str) -> list[dict]:
    """각주 본문이 모델 그룹별 문장으로 나뉘면(문장이 `(모델…)` 로 시작) 그룹별 지문·모델을 돌려준다(검색 계층이 질문 모델로 고를 수 있게)."""
    parts = [x.strip() for x in _PART_SPLIT.split(window)]
    if len(parts) < 2 or sum(1 for x in parts if model_codes(x)) < 2:
        return []
    return [{"models": model_codes(x), "sha256": sha256_text(x), "chars": len(x)} for x in parts]


def table_spans(
    s_text: str, t_text: str, s_anchor: str, t_anchor: str, t_end_anchor: str | None
) -> tuple[str, str]:
    """표 연속 구간. source: source_anchor ~ 청크 끝(쪽 번호 제외), target: target_anchor ~ 끝 앵커(없으면 청크 끝)."""
    (sa, sb), (ta, tb) = table_bounds(s_text, t_text, s_anchor, t_anchor, t_end_anchor)
    return s_text[sa:sb], t_text[ta:tb]


def table_bounds(
    s_text: str, t_text: str, s_anchor: str, t_anchor: str, t_end_anchor: str | None
) -> tuple[tuple[int, int], tuple[int, int]]:
    """table_spans 가 돌려주는 두 구간의 (시작, 끝) — 각각 정규화된 source/target 본문 기준."""
    si = s_text.find(s_anchor)
    s_end = si + len(_PAGE_NO_TAIL.sub("", s_text[si:]))
    ti = t_text.find(t_anchor)
    te = t_text.find(t_end_anchor, ti + 1) if t_end_anchor else -1
    t_end = te if te >= 0 else ti + len(_PAGE_NO_TAIL.sub("", t_text[ti:]))
    return _strip_bounds(s_text, si, s_end), _strip_bounds(t_text, ti, t_end)


def norm_with_index(raw: str) -> tuple[str, list[int]]:
    """`norm(raw)` 와 정규화 문자 위치 → 원문 위치 대응표(공백 구간은 원문 공백 구간의 첫 글자)."""
    parts: list[str] = []
    idx: list[int] = []
    prev_end = -1
    for m in re.finditer(r"\S+", raw):
        if parts:
            parts.append(" ")
            idx.append(prev_end)
        parts.append(m.group())
        idx.extend(range(m.start(), m.end()))
        prev_end = m.end()
    return "".join(parts), idx


def raw_span(raw: str, a: int, b: int, expected: str) -> str:
    """정규화 구간 [a, b) 에 해당하는 원문(줄바꿈·공백 보존). 대응이 어긋나면 ValueError(조용히 다른 위치를 고르지 않는다)."""
    n, idx = norm_with_index(raw)
    if n != norm(raw) or not (0 <= a < b <= len(n)) or n[a:b] != expected:
        raise ValueError("정규화 구간을 원문 위치에 대응시킬 수 없음")
    out = raw[idx[a] : idx[b - 1] + 1]
    if norm(out) != expected:
        raise ValueError("원문 구간이 정규화 구간과 일치하지 않음")
    return out


def _find_unique(haystack: str, needle: str) -> int | None:
    first = haystack.find(needle)
    if first < 0 or haystack.find(needle, first + 1) >= 0:
        return None
    return first


def _marker_token_in(anchor: str, marker: str) -> bool:
    return (
        re.search(rf"(?:(?<=\s)|^|(?<=[가-힣A-Za-z)\]])){re.escape(marker)}(?=\s|:|$)", anchor)
        is not None
    )


def make_link(
    chunks: Mapping[str, Mapping],
    *,
    document_id: str,
    relation_type: str,
    source_page: int,
    source_anchor: str,
    target_page: int,
    target_anchor: str,
    marker: str | None,
    status: str,
    target_end_anchor: str | None = None,
    scope_note: str = "",
    evidence: Mapping | None = None,
    review_notes: str = "",
) -> dict:
    """앵커를 청크 본문에서 찾아 연결 레코드를 만든다. 앵커가 없거나 둘 이상이면 ValueError.

    footnote_body: 단방향(source 가 들어오면 각주 본문을 붙임). table_continuation: 양방향(source/target 어느 쪽이 들어와도
    반대편의 필요한 구간만 붙임). 전체 쪽을 붙이지 않도록 구간 길이를 제한한다.
    """
    src_id, tgt_id = (
        f"{document_id}:p{source_page:04d}:0001",
        f"{document_id}:p{target_page:04d}:0001",
    )
    for cid in (src_id, tgt_id):
        if cid not in chunks:
            raise ValueError(f"청크 없음: {cid}")
    s_text, t_text = norm(chunks[src_id]["text"]), norm(chunks[tgt_id]["text"])
    if _find_unique(s_text, norm(source_anchor)) is None:
        raise ValueError(f"source_anchor 가 없거나 모호함: {source_anchor!r}")
    t_pos = _find_unique(t_text, norm(target_anchor))
    if t_pos is None:
        raise ValueError(f"target_anchor 가 없거나 모호함: {target_anchor!r}")
    marker_part = f":fn{marker}" if marker else ":tbl"
    rec: dict = {
        "schema_version": SCHEMA_VERSION,
        "link_id": f"{document_id}:p{source_page:04d}->p{target_page:04d}{marker_part}:{sha256_text(norm(source_anchor))[:6]}",
        "document_id": document_id,
        "relation_type": relation_type,
        "source_chunk_id": src_id,
        "source_page": source_page,
        "target_chunk_id": tgt_id,
        "target_page": target_page,
        "footnote_marker": marker,
        "source_anchor": norm(source_anchor),
        "target_anchor": norm(target_anchor),
        "target_end_anchor": norm(target_end_anchor) if target_end_anchor else None,
        "scope_note": scope_note,
        "evidence": dict(evidence or {}),
        "status": status,
        "review_notes": review_notes,
    }
    if relation_type == "table_continuation":
        src_span, tgt_span = table_spans(
            s_text, t_text, rec["source_anchor"], rec["target_anchor"], rec["target_end_anchor"]
        )
        rec.update(
            direction="bidirectional",
            target_body_sha256=sha256_text(tgt_span),
            footnote_models=model_codes(tgt_span),
            target_span_chars=len(tgt_span),
            source_span_sha256=sha256_text(src_span),
            source_span_chars=len(src_span),
            source_span_models=model_codes(src_span),
        )
    else:
        window = footnote_window(t_text, t_pos, marker, rec["target_end_anchor"])
        rec.update(
            direction="forward",
            target_body_sha256=sha256_text(window),
            footnote_models=model_codes(window),
            target_span_chars=len(window),
            body_parts=body_parts(window),
        )
    return rec


@dataclass(frozen=True)
class Problem:
    code: str
    link_id: str
    message: str
    level: str = "error"  # error | warning


def _page_of(chunk_id: str) -> tuple[str, int] | None:
    m = _CHUNK_ID_RE.match(chunk_id)
    return (m["doc"], int(m["page"])) if m else None


def validate_links(
    links: Iterable[Mapping],
    chunks: Mapping[str, Mapping],
    pdf_texts: Mapping[tuple[str, int], str] | None = None,
) -> list[Problem]:
    """연결 sidecar 를 청크(및 선택적으로 원본 PDF 텍스트)와 대조한다. 오류가 하나도 없어야 사용할 수 있다."""
    probs: list[Problem] = []
    seen_ids: set[str] = set()
    seen_keys: set[tuple] = set()
    for link in links:
        lid = str(link.get("link_id", "<없음>"))

        def err(code: str, msg: str, level: str = "error", _lid: str = lid) -> None:
            probs.append(Problem(code, _lid, msg, level))

        missing = [k for k in _REQUIRED if k not in link]
        if missing:
            err("E_SCHEMA", f"필수 필드 누락: {missing}")
            continue
        if link["schema_version"] != SCHEMA_VERSION:
            err("E_SCHEMA", f"schema_version {link['schema_version']} != {SCHEMA_VERSION}")
        if link["relation_type"] not in RELATION_TYPES:
            err("E_SCHEMA", f"relation_type 허용값 아님: {link['relation_type']}")
        if link["status"] not in STATUSES:
            err("E_STATUS", f"status 허용값 아님: {link['status']}")
        if lid in seen_ids:
            err("E_DUP_ID", "link_id 중복")
        seen_ids.add(lid)
        key = (
            link["source_chunk_id"],
            link["target_chunk_id"],
            link.get("footnote_marker"),
            link["source_anchor"],
            link["target_anchor"],
        )
        if key in seen_keys:
            err("E_DUP_LINK", "같은 연결이 중복됨")
        seen_keys.add(key)

        s_id, t_id = link["source_chunk_id"], link["target_chunk_id"]
        if s_id == t_id:
            err("E_SELF_REF", "자기 자신을 가리키는 연결")
            continue
        sp, tp = _page_of(s_id), _page_of(t_id)
        for name, cid, pg in (("source", s_id, sp), ("target", t_id, tp)):
            if cid not in chunks:
                err(f"E_{name.upper()}_MISSING", f"{name} 청크가 없음: {cid}")
            if pg is None:
                err("E_SCHEMA", f"{name} chunk_id 형식 오류: {cid}")
        if sp is None or tp is None or s_id not in chunks or t_id not in chunks:
            continue
        if not (
            sp[0]
            == tp[0]
            == link["document_id"]
            == chunks[s_id].get("document_id")
            == chunks[t_id].get("document_id")
        ):
            err("E_DOC_MISMATCH", f"문서 불일치: {sp[0]} / {tp[0]} / {link['document_id']}")
            continue
        if sp[1] != link["source_page"] or tp[1] != link["target_page"]:
            err(
                "E_PAGE_MISMATCH",
                f"쪽 번호가 chunk_id 와 다름: {sp[1]}/{tp[1]} vs {link['source_page']}/{link['target_page']}",
            )
        gap = tp[1] - sp[1]
        if gap < 1 or gap > MAX_PAGE_GAP:
            err("E_DIRECTION", f"target 은 source 보다 1~{MAX_PAGE_GAP}쪽 뒤여야 함(현재 {gap})")

        s_text, t_text = norm(chunks[s_id]["text"]), norm(chunks[t_id]["text"])
        s_anchor, t_anchor = link["source_anchor"], link["target_anchor"]
        marker = link.get("footnote_marker")
        for name, a in (("source", s_anchor), ("target", t_anchor)):
            if not ANCHOR_MIN <= len(a) <= ANCHOR_MAX:
                err("E_ANCHOR_LEN", f"{name}_anchor 길이 {len(a)} (허용 {ANCHOR_MIN}~{ANCHOR_MAX})")
        if _find_unique(s_text, s_anchor) is None:
            err("E_ANCHOR_SOURCE", "source_anchor 가 source 청크에 정확히 1번 나타나지 않음")
            continue
        t_pos = _find_unique(t_text, t_anchor)
        if t_pos is None:
            err("E_ANCHOR_TARGET", "target_anchor 가 target 청크에 정확히 1번 나타나지 않음")
            continue
        if link["relation_type"] == "footnote_body":
            if not marker or not str(marker).isdigit():
                err("E_MARKER", "footnote_body 는 숫자 footnote_marker 가 필요")
            else:
                if not _marker_token_in(s_anchor, str(marker)):
                    err("E_MARKER_SOURCE", f"source_anchor 안에 각주 번호 {marker} 토큰이 없음")
                if not re.match(rf"{re.escape(str(marker))} ", t_anchor):
                    err("E_MARKER_TARGET", f"target_anchor 는 '{marker} '로 시작해야 함")
                n_defs = sum(1 for n, _ in _def_positions(t_text) if n == int(marker))
                src_defs = sum(1 for n, _ in _def_positions(s_text) if n == int(marker))
                if n_defs > 1 or src_defs > 0:
                    msg = f"각주 번호 {marker} 가 여러 표에서 재사용됨(target 정의 {n_defs}개, source 쪽 정의 {src_defs}개) — 앵커로만 구분"
                    err("W_MARKER_COLLISION", msg, "warning")
                    if link["status"] == "VERIFIED" and not str(link.get("scope_note", "")).strip():
                        err(
                            "E_COLLISION_UNEXPLAINED",
                            "번호 충돌 연결을 VERIFIED 로 두려면 scope_note 에 표 범위가 필요",
                        )
        t_end = link.get("target_end_anchor")
        if t_end and t_text.find(t_end, t_pos + 1) < 0:
            err("E_END_ANCHOR", "target_end_anchor 가 target 청크의 target_anchor 뒤에 없음")
            continue
        if link["direction"] not in DIRECTIONS:
            err("E_SCHEMA", f"direction 허용값 아님: {link['direction']}")
        want_dir = "bidirectional" if link["relation_type"] == "table_continuation" else "forward"
        if link["direction"] != want_dir:
            err(
                "E_DIRECTION_TYPE",
                f"{link['relation_type']} 의 direction 은 {want_dir} 여야 함(footnote_body 를 양방향화하지 않음)",
            )
        if link["relation_type"] == "table_continuation":
            src_span, tgt_span = table_spans(s_text, t_text, s_anchor, t_anchor, t_end)
            _check_table(link, err, s_text, t_text, src_span, tgt_span)
            window = tgt_span
        else:
            try:
                window = footnote_window(t_text, t_pos, marker, t_end)
            except ValueError as e:
                err("E_WINDOW", str(e))
                continue
            if body_parts(window) != list(link.get("body_parts", [])):
                err("E_PARTS", "모델 그룹별 각주 부분(body_parts)이 원문과 다름")
        if sha256_text(window) != link["target_body_sha256"]:
            err(
                "E_BODY_HASH",
                "target 구간 지문이 청크와 다름(원문이 바뀌었거나 앵커가 다른 구간을 가리킴)",
            )
        if model_codes(window) != list(link.get("footnote_models", [])):
            err(
                "E_MODELS",
                f"적용 모델이 원문과 다름: sidecar={link.get('footnote_models')} 원문={model_codes(window)}",
            )
        if link.get("target_span_chars") != len(window):
            err("E_SPAN_CHARS", "target_span_chars 가 원문 구간 길이와 다름")

        if pdf_texts is not None:
            ptxt = pdf_texts.get((link["document_id"], link["target_page"]))
            stxt = pdf_texts.get((link["document_id"], link["source_page"]))
            if ptxt is None or stxt is None:
                err("E_PDF_MISSING", "PDF 텍스트를 받지 못함", "warning")
            else:
                pn, sn = _pdf_norm(ptxt), _pdf_norm(stxt)
                if _find_unique(sn, s_anchor) is None:
                    err("E_PDF_SOURCE", "source_anchor 가 원본 PDF 쪽 텍스트에 없음/모호")
                p_pos = _find_unique(pn, t_anchor)
                if p_pos is None:
                    err("E_PDF_TARGET", "target_anchor 가 원본 PDF 쪽 텍스트에 없음/모호")
                else:
                    try:
                        if link["relation_type"] == "table_continuation":
                            psrc, pw = table_spans(sn, pn, s_anchor, t_anchor, t_end)
                            if sha256_text(psrc) != link.get("source_span_sha256"):
                                err("E_PDF_BODY", "source 표 구간 지문이 원본 PDF 와 다름")
                        else:
                            pw = footnote_window(pn, p_pos, marker, t_end)
                    except ValueError as e:
                        err("E_PDF_BODY", f"원본 PDF 에서 구간을 정할 수 없음: {e}")
                        continue
                    if sha256_text(pw) != link["target_body_sha256"]:
                        err("E_PDF_BODY", "target 구간 지문이 원본 PDF 와 다름")
                    if unit_tokens(pw) != unit_tokens(window) or model_codes(pw) != model_codes(
                        window
                    ):
                        err("E_PDF_UNITS", "수치·단위·모델이 PDF 와 청크 사이에서 다름")
    return probs


def _check_table(
    link: Mapping, err, s_text: str, t_text: str, src_span: str, tgt_span: str
) -> None:
    for name, span, whole, h, n in (
        ("source", src_span, s_text, link.get("source_span_sha256"), link.get("source_span_chars")),
        ("target", tgt_span, t_text, link.get("target_body_sha256"), link.get("target_span_chars")),
    ):
        if not span:
            err("E_SPAN", f"{name} 구간이 비어 있음")
            continue
        if len(span) > SPAN_MAX_CHARS or len(span) > SPAN_MAX_RATIO * len(whole):
            err(
                "E_SPAN_TOO_LARGE",
                f"{name} 구간이 필요한 범위를 넘음({len(span)}자 / 쪽 {len(whole)}자) — 쪽 전체 추가 지양",
            )
        if h != sha256_text(span):
            err("E_SPAN_HASH", f"{name} 구간 지문이 청크와 다름")
        if n != len(span):
            err("E_SPAN_CHARS", f"{name}_span_chars 가 원문 구간 길이와 다름")
    if model_codes(src_span) != list(link.get("source_span_models", [])):
        err("E_MODELS", "source 구간의 모델이 원문과 다름")


def _pdf_norm(text: str) -> str:
    """청크 생성과 같은 규칙으로 제어 문자를 제거한 뒤 공백을 정규화한다."""
    return norm("".join(ch for ch in text if ch >= " " or ch in "\n\t"))


_DEF_RE = re.compile(r"(?:(?<=\s)|^)([1-9]) (?=[가-힣A-Za-z‘'(])")
_MARK_RE = re.compile(r"(?<=[가-힣A-Za-z)\]%])\s([1-9])(?=\s|:)")


def _def_positions(ntext: str) -> list[tuple[int, int]]:
    """각주 정의 블록(번호가 증가하는 연속 정의, 2개 이상)에 속한 (번호, 위치) 목록."""
    hits = [(m.start(), int(m.group(1))) for m in _DEF_RE.finditer(ntext)]
    out: list[tuple[int, int]] = []
    block: list[tuple[int, int]] = []
    for pos, n in hits + [(10**9, 0)]:
        if block and (pos - block[-1][0] > 260 or n <= block[-1][1]):
            if len(block) >= 2:
                out.extend((num, p) for p, num in block)
            block = []
        if n:
            block.append((pos, n))
    return out


def _def_numbers(ntext: str) -> dict[int, int]:
    return {n: p for n, p in _def_positions(ntext)}


def detect_candidates(chunks: Mapping[str, Mapping]) -> list[dict]:
    """인접 쪽에서 '쪽 안에 정의가 없는 각주 번호가 다음 쪽 정의 블록에 있는' 후보를 찾는다(보수적 휴리스틱).

    번호가 같은 다른 각주가 원래 쪽에 이미 정의돼 있으면(번호 충돌) 찾지 못한다 → 그런 연결은 큐레이션 대상이다.
    결과는 모두 REVIEW_REQUIRED 이며 검색에 쓰면 안 된다.
    """
    by_page: dict[tuple[str, int], tuple[str, str]] = {}
    for cid, c in chunks.items():
        pg = _page_of(cid)
        if pg:
            by_page[pg] = (cid, norm(c["text"]))
    out: list[dict] = []
    for (doc, page), (s_id, s_text) in sorted(by_page.items()):
        nxt = by_page.get((doc, page + 1))
        if not nxt:
            continue
        t_id, t_text = nxt
        s_defs, t_defs = _def_numbers(s_text), _def_numbers(t_text)
        markers: dict[int, int] = {}
        for m in _MARK_RE.finditer(s_text):
            markers.setdefault(int(m.group(1)), m.start())
        for n, mpos in sorted(markers.items()):
            if n in s_defs or n not in t_defs:
                continue
            s_a = s_text[max(0, mpos - 30) : mpos + 40].strip()
            t_a = t_text[t_defs[n] : t_defs[n] + 36].strip()
            out.append(
                {
                    "document_id": doc,
                    "source_chunk_id": s_id,
                    "source_page": page,
                    "target_chunk_id": t_id,
                    "target_page": page + 1,
                    "footnote_marker": str(n),
                    "source_anchor_hint": s_a,
                    "target_anchor_hint": t_a,
                    "status": "REVIEW_REQUIRED",
                    "method": "heuristic_adjacent_page",
                }
            )
    return out


def load_chunks(path: str | Path) -> dict[str, dict]:
    chunks: dict[str, dict] = {}
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                c = json.loads(line)
                chunks[c["chunk_id"]] = c
    return chunks


def load_links(path: str | Path) -> list[dict]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def write_links(path: str | Path, links: Iterable[Mapping]) -> None:
    with Path(path).open("w", encoding="utf-8", newline="\n") as f:
        for link in links:
            f.write(json.dumps(link, ensure_ascii=False, sort_keys=True) + "\n")


def links_by_source(
    links: Iterable[Mapping], *, usable: tuple[str, ...] = ("VERIFIED", "TEXT_VERIFIED")
) -> dict[str, list[dict]]:
    """검색 계층용 조회: source_chunk_id → 사용 가능한 연결 목록(REVIEW_REQUIRED 는 제외)."""
    out: dict[str, list[dict]] = {}
    for link in links:
        if link["status"] in usable:
            out.setdefault(link["source_chunk_id"], []).append(dict(link))
    return out


def links_by_target(
    links: Iterable[Mapping], *, usable: tuple[str, ...] = ("VERIFIED", "TEXT_VERIFIED")
) -> dict[str, list[dict]]:
    """역방향 조회: target_chunk_id → 양방향(table_continuation) 연결만. footnote_body 는 단방향이라 제외한다."""
    out: dict[str, list[dict]] = {}
    for link in links:
        if link["status"] in usable and link.get("direction") == "bidirectional":
            out.setdefault(link["target_chunk_id"], []).append(dict(link))
    return out


def attachment(
    link: Mapping, chunks: Mapping[str, Mapping], retrieved: str, raw: bool = False
) -> dict | None:
    """검색 계층용 참고 구현: 검색된 쪽(`retrieved` = source|target) 기준으로 붙일 원문 구간을 돌려준다.

    - source 가 검색됨: 각주 본문(footnote_body) 또는 target 의 표 연속 구간.
    - target 이 검색됨: 양방향(table_continuation)일 때만 source 의 표 연속 구간, 단방향이면 None.
    반환 text 는 공백 정규화된 원문 구간이며 chunk_id·page 는 구간이 실제로 있는 청크의 것이다(출처를 바꾸지 않는다).
    쪽 전체가 아니라 필요한 구간만 돌려주고, 구간을 못 정하면 ValueError 가 난다.
    `raw=True` 이면 같은 구간을 **원문 줄바꿈·공백 그대로** 돌려준다(정규화 구간 ↔ 원문 위치를 대응시키며, 대응이
    어긋나면 ValueError). 기본값(False)은 기존과 같이 공백 정규화 텍스트다.
    """
    s_raw, t_raw = chunks[link["source_chunk_id"]]["text"], chunks[link["target_chunk_id"]]["text"]
    s_text, t_text = norm(s_raw), norm(t_raw)
    t_end = link.get("target_end_anchor")
    if link["relation_type"] == "table_continuation":
        (sa, sb), (ta, tb) = table_bounds(
            s_text, t_text, link["source_anchor"], link["target_anchor"], t_end
        )
        if retrieved == "source":
            cid, page, raw_text, (a, b), nt = (
                link["target_chunk_id"],
                link["target_page"],
                t_raw,
                (ta, tb),
                t_text,
            )
        else:
            cid, page, raw_text, (a, b), nt = (
                link["source_chunk_id"],
                link["source_page"],
                s_raw,
                (sa, sb),
                s_text,
            )
    else:
        if retrieved != "source":
            return None
        pos = t_text.find(link["target_anchor"])
        a, b = footnote_bounds(t_text, pos, link.get("footnote_marker"), t_end)
        cid, page, raw_text, nt = link["target_chunk_id"], link["target_page"], t_raw, t_text
    expected = nt[a:b]
    return {
        "chunk_id": cid,
        "page": page,
        "text": raw_span(raw_text, a, b, expected) if raw else expected,
    }


# ── 파일 단위 기준 청크 SHA(meta) ──
META_VERSION = 1


class SidecarMismatch(Exception):
    """sidecar 가 현재 청크 파일과 맞지 않음(청크가 바뀌었는데 재생성·재검증하지 않은 경우)."""


def default_meta_path(links_path: str | Path) -> Path:
    return Path(links_path).with_suffix(".meta.json")


def build_meta(
    chunks_path: str | Path, links_path: str | Path, n_chunks: int, n_links: int
) -> dict:
    return {
        "meta_version": META_VERSION,
        "schema_version": SCHEMA_VERSION,
        "chunks_sha256": sha256_file(chunks_path),
        "chunk_count": n_chunks,
        "links_file": Path(links_path).name,
        "links_sha256": sha256_text_file_lf(links_path),
        "link_count": n_links,
        "generator": "scripts/build_footnote_links.py",
        "note": "chunks_sha256 가 현재 청크 파일과 다르면 사용하지 말고 재생성·재검증(docs/FOOTNOTE_LINKS.md)",
    }


def check_meta(
    meta: Mapping, chunks_path: str | Path, links_path: str | Path, n_chunks: int, n_links: int
) -> list[Problem]:
    probs: list[Problem] = []

    def err(code: str, msg: str) -> None:
        probs.append(Problem(code, "<meta>", msg))

    if meta.get("meta_version") != META_VERSION or meta.get("schema_version") != SCHEMA_VERSION:
        err(
            "E_META_SCHEMA",
            f"meta/schema 버전 불일치: {meta.get('meta_version')}/{meta.get('schema_version')}",
        )
    actual = sha256_file(chunks_path)
    if meta.get("chunks_sha256") != actual:
        err(
            "E_CHUNKS_SHA",
            f"기준 chunks_sha256 {meta.get('chunks_sha256')} != 현재 청크 파일 {actual} — 재생성·재검증 필요",
        )
    if meta.get("chunk_count") != n_chunks:
        err("E_CHUNK_COUNT", f"기준 청크 수 {meta.get('chunk_count')} != 현재 {n_chunks}")
    if meta.get("links_sha256") != sha256_text_file_lf(links_path):
        err(
            "E_LINKS_SHA",
            "meta 의 links_sha256 가 현재 sidecar 파일과 다름(sidecar 가 meta 없이 수정됨)",
        )
    if meta.get("link_count") != n_links:
        err("E_LINK_COUNT", f"meta 의 link_count {meta.get('link_count')} != 현재 {n_links}")
    return probs


def load_links_checked(
    links_path: str | Path, chunks_path: str | Path, meta_path: str | Path | None = None
) -> list[dict]:
    """검색 계층용 로더: 시작할 때 청크 SHA 가 기준과 다르면 SidecarMismatch 로 거부한다(index_meta.chunks_sha256 와 같은 방식)."""
    mp = Path(meta_path) if meta_path else default_meta_path(links_path)
    if not mp.exists():
        raise SidecarMismatch(f"meta 파일이 없음: {mp}")
    links = load_links(links_path)
    probs = check_meta(
        json.loads(mp.read_text(encoding="utf-8")),
        chunks_path,
        links_path,
        len(load_chunks(chunks_path)),
        len(links),
    )
    if probs:
        raise SidecarMismatch("; ".join(f"{p.code}: {p.message}" for p in probs))
    return links


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="표·각주 연결 sidecar 검증(오프라인, 읽기 전용)")
    ap.add_argument("--chunks", default="data/processed/chunks.jsonl")
    ap.add_argument("--links", default="data/footnote_links.jsonl")
    ap.add_argument("--meta", help="기준 chunks_sha256 meta(기본: --links 옆 *.meta.json)")
    ap.add_argument(
        "--pdf-dir", help="원본 PDF 폴더(<document_id>.pdf). 주면 앵커·지문을 PDF 텍스트와도 대조"
    )
    ap.add_argument("--expect-chunks-sha")
    a = ap.parse_args(argv)
    before = sha256_file(a.chunks)
    if a.expect_chunks_sha and not before.startswith(a.expect_chunks_sha):
        print(f"[오류] chunks sha256 {before} != 기대 {a.expect_chunks_sha}")
        return 2
    chunks, links = load_chunks(a.chunks), load_links(a.links)
    meta_path = Path(a.meta) if a.meta else default_meta_path(a.links)
    if not meta_path.exists():
        print(f"[error] E_META_MISSING <meta>: meta 파일이 없음: {meta_path}")
        return 2
    meta_probs = check_meta(
        json.loads(meta_path.read_text(encoding="utf-8")),
        a.chunks,
        a.links,
        len(chunks),
        len(links),
    )
    for p in meta_probs:
        print(f"[{p.level}] {p.code} {p.link_id}: {p.message}")
    if any(p.code == "E_CHUNKS_SHA" for p in meta_probs):
        return 2  # 기준 청크가 다르면 개별 연결 검증은 의미가 없다
    pdf_texts = None
    if a.pdf_dir:
        import pymupdf

        pdf_texts = {}
        for doc in sorted({link["document_id"] for link in links}):
            with pymupdf.open(Path(a.pdf_dir) / f"{doc}.pdf") as pdf:
                for link_page in range(len(pdf)):
                    pdf_texts[(doc, link_page + 1)] = pdf[link_page].get_text("text")
    probs = meta_probs + validate_links(links, chunks, pdf_texts)
    errors = [p for p in probs if p.level == "error"]
    for p in probs[len(meta_probs) :]:
        print(f"[{p.level}] {p.code} {p.link_id}: {p.message}")
    after = sha256_file(a.chunks)
    status = {st: sum(1 for link in links if link["status"] == st) for st in STATUSES}
    print(
        json.dumps(
            {
                "links": len(links),
                "status": status,
                "errors": len(errors),
                "warnings": len(probs) - len(errors),
                "chunks_sha256": after,
                "chunks_unchanged": before == after,
            },
            ensure_ascii=False,
        )
    )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
