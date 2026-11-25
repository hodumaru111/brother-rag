"""범용 수집 P2(PDF) 테스트. PDF 는 모두 실행 중 임시 경로에 pymupdf 로 합성한다(저장소에 PDF·청크 없음).

pymupdf·pdfplumber 는 `ingest` extra 라서 설치되어 있지 않으면 건너뛴다.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

pymupdf = pytest.importorskip("pymupdf")
pytest.importorskip("pdfplumber")

from brag.ingest import pipeline as prod  # noqa: E402  (운영 파이프라인: 읽기 전용 비교 기준)
from brag.ingest.universal import bench, cli  # noqa: E402
from brag.ingest.universal.chunker import ChunkPolicy, chunk_document  # noqa: E402
from brag.ingest.universal.event_log import EventLog  # noqa: E402
from brag.ingest.universal.limits import Limits  # noqa: E402
from brag.ingest.universal.models import Status  # noqa: E402
from brag.ingest.universal.parsers.pdf import (  # noqa: E402
    PdfPlumberExtractor,
    PyMuPdfExtractor,
    sections_by_page,
)
from brag.ingest.universal.pdf_chunker import blocks_for_validation  # noqa: E402
from brag.ingest.universal.pdf_pipeline import PdfPolicy, extract_pdf  # noqa: E402
from brag.ingest.universal.pipeline import PipelineConfig, process_paths  # noqa: E402
from brag.ingest.universal.validator import validate_chunks  # noqa: E402

# ───────────────────────── PDF 합성 ─────────────────────────
LONG = " ".join(f"문장 {i}번은 설정 값을 확인한 뒤 다음 단계로 넘어갑니다." for i in range(1, 12))


def make_pdf(pages: list, toc: list | None = None) -> bytes:
    """pages 항목: str(본문) | "" (빈 쪽) | dict(blocks=[(kind,text)], table=rows, image=True)."""
    doc = pymupdf.open()
    for spec in pages:
        page = doc.new_page()
        if isinstance(spec, str):
            if spec:
                page.insert_text((72, 72), spec, fontname="korea", fontsize=11)
            continue
        y = 56.0
        for kind, text in spec.get("blocks", []):
            lines = 1 if kind == "h" else -(-len(text) // 44) + 1
            height = 26 if kind == "h" else 13 * lines + 4
            y = spec.get("y", {}).get(text, y)
            rc = page.insert_textbox(
                pymupdf.Rect(56, y, 540, y + height),
                text,
                fontname="korea",
                fontsize=15 if kind == "h" else 10,
            )
            assert rc >= 0, "합성 PDF 본문이 상자에 들어가지 않음"
            y += height + 8
        rows = spec.get("table")
        if rows:
            top = spec.get("table_top", 130)
            for r, row in enumerate(rows):
                for c, val in enumerate(row):
                    rect = pymupdf.Rect(
                        56 + c * 120, top + r * 22, 56 + (c + 1) * 120, top + (r + 1) * 22
                    )
                    page.draw_rect(rect, color=(0, 0, 0), width=0.7)
                    page.insert_text((rect.x0 + 5, rect.y0 + 15), val, fontname="korea", fontsize=9)
        if spec.get("image"):
            pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 80, 80), False)
            pix.clear_with(190)
            full = spec["image"] == "full"
            page.insert_image(
                pymupdf.Rect(20, 20, 570, 820) if full else pymupdf.Rect(300, 600, 400, 700),
                pixmap=pix,
            )
    if toc:
        doc.set_toc(toc)
    return doc.tobytes()


def write_pdf(tmp: Path, name: str, data: bytes) -> Path:
    d = tmp / "in"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_bytes(data)
    return p


def cfg(**kw) -> PipelineConfig:
    kw.setdefault("allow_unknown_permission", True)
    # These original fixtures exercise structure extraction, explicitly opt in.
    kw.setdefault("pdf", PdfPolicy(detect_tables=True))
    kw.setdefault("policy", ChunkPolicy(pdf_strategy="section"))
    return PipelineConfig(**kw)


def run(tmp: Path, files: dict[str, bytes], config: PipelineConfig | None = None, **kw):
    paths = [write_pdf(tmp, n, b) for n, b in files.items()]
    out = kw.pop("out", tmp / "out")
    summary = process_paths(paths, config or cfg(), out, **kw)
    events = [json.loads(x) for x in summary.log_path.read_text(encoding="utf-8").splitlines()]
    return summary, events


def one(summary, name):
    return next(r for r in summary.results if r.file_name == name)


def extract(
    data: bytes, policy: PdfPolicy | None = None, factories=None, limits: Limits | None = None
):
    log = EventLog(None, "t1")
    ex = extract_pdf(
        data, "doc-" + "a" * 16, "b" * 64, limits or Limits(), policy or PdfPolicy(), log, factories
    )
    return ex, log


SIMPLE = [
    {"blocks": [("h", "제1장 소개"), ("p", "첫 쪽의 본문입니다. " + LONG)]},
    {"blocks": [("h", "제2장 사용"), ("p", "둘째 쪽의 본문입니다. " + LONG)]},
    {"blocks": [("h", "제3장 정리"), ("p", "셋째 쪽의 본문입니다. " + LONG)]},
]
SIMPLE_TOC = [[1, "제1장 소개", 1], [1, "제2장 사용", 2], [1, "제3장 정리", 3]]
TABLE_ROWS = [["모델", "속도", "용지"]] + [
    [f"M{n}00", str(20 + 5 * n), str(50 + 25 * n)] for n in range(1, 30)
]


# 주입용 추출기(실제 추출기를 감싸 특정 쪽만 실패·누락·깨짐·표 오류를 일으킨다)
class Flaky(PyMuPdfExtractor):
    def __init__(self, data, fail=(), empty=(), garble=(), table_error=(), calls=None):
        super().__init__(data)
        self.fail, self.empty, self.garble, self.table_error = (
            set(fail),
            set(empty),
            set(garble),
            set(table_error),
        )
        self.calls = calls if calls is not None else []

    def extract_page(self, index):
        self.calls.append(index + 1)
        page = index + 1
        if page in self.fail:
            raise RuntimeError("boom 비밀 a@b.co C:\\Users\\bob\\x.pdf")
        ex = super().extract_page(index)
        if page in self.empty:
            ex.text, ex.blocks = "", []
        if page in self.garble:
            ex.text = "\ufffd" * max(len(ex.text), 10)
            ex.blocks = [(b, "\ufffd" * len(t)) for b, t in ex.blocks]
        if page in self.table_error:
            ex.tables, ex.table_error = [], True  # 감지 예외: 표는 비어 있고 오류만 남는다
        return ex


class FlakyFallback(PdfPlumberExtractor):
    def __init__(self, data, fail=(), empty=(), garble=(), table_error=(), calls=None):
        super().__init__(data)
        self.fail, self.empty, self.garble, self.table_error = (
            set(fail),
            set(empty),
            set(garble),
            set(table_error),
        )
        self.calls = calls if calls is not None else []

    def extract_page(self, index):
        self.calls.append(index + 1)
        page = index + 1
        if page in self.fail:
            raise RuntimeError("fallback boom")
        ex = super().extract_page(index)
        if page in self.empty:
            ex.text, ex.blocks = "", []
        if page in self.garble:
            ex.text = "\ufffd" * max(len(ex.text), 10)
        if page in self.table_error:
            ex.tables, ex.table_error = [], True  # 감지 예외: 표는 비어 있고 오류만 남는다
        return ex


def factories(primary_kw=None, fallback_kw=None, p_calls=None, f_calls=None):
    return (
        lambda d: Flaky(d, calls=p_calls, **(primary_kw or {})),
        lambda d: FlakyFallback(d, calls=f_calls, **(fallback_kw or {})),
    )


# ───────────────────────── 정상 입력 ─────────────────────────
def test_multipage_pdf_ok_with_one_based_pages(tmp_path):
    s, _ = run(tmp_path, {"m.pdf": make_pdf(SIMPLE, SIMPLE_TOC)})
    r = one(s, "m.pdf")
    assert r.status is Status.OK and r.detection.format == "pdf" and not r.detection.ext_mismatch
    assert r.document.effective_format == "pdf" and r.document.parser["name"] == "pymupdf"
    assert r.document.indexable and s.log_violations == 0
    stats = r.document.pdf["page_stats"]
    assert stats["pages_total"] == 3 and stats["pages_ok"] == 3 and stats["pages_failed"] == 0
    pages = [(c.locators[0].page_start, c.locators[0].page_end) for c in r.chunks]
    assert pages == [(1, 1), (2, 2), (3, 3)]
    assert all(c.chunk_uid.startswith(r.document.doc_id + ":pg") for c in r.chunks)
    assert {"applicable_models"}.isdisjoint(r.chunks[0].to_dict())  # 모델·가짜 값 없음


def test_toc_headings_and_section_path():
    toc = [[1, "문서", 1], [2, "설치", 1], [3, "무선", 2], [2, "사용", 3]]
    data = make_pdf(
        [
            {"blocks": [("h", "문서"), ("h", "설치"), ("p", "설치 본문입니다.")]},
            {"blocks": [("h", "무선"), ("p", "무선 본문입니다.")]},
            {"blocks": [("p", "앞 문단입니다."), ("h", "사용"), ("p", "사용 본문입니다.")]},
        ],
        toc,
    )
    ex, _ = extract(data)
    heads = [(b.text, b.level, b.heading_path) for b in ex.parsed.blocks if b.kind == "heading"]
    assert heads == [
        ("문서", 1, ("문서",)),
        ("설치", 2, ("문서", "설치")),
        ("무선", 3, ("문서", "설치", "무선")),
        ("사용", 2, ("문서", "사용")),
    ]
    p3 = [b for b in ex.parsed.blocks if b.locator.page_start == 3]
    assert p3[0].heading_path == ("문서", "설치", "무선")  # 제목 앞 문단은 이전 절
    assert p3[2].heading_path == ("문서", "사용") and p3[2].kind == "paragraph"
    assert ex.parsed.meta["page_sections"][2] == ("무선", "Home > 설치 > 무선")


def test_korean_and_english_text(tmp_path):
    data = make_pdf(["한글 문장입니다. English sentence stays intact 12345."])
    s, _ = run(tmp_path, {"e.pdf": data})
    r = one(s, "e.pdf")
    assert r.status is Status.OK and "English sentence stays intact 12345" in r.chunks[0].text
    assert "한글 문장입니다" in r.chunks[0].text


def test_table_blocks_keep_header_rows_and_exclude_cell_text_blocks():
    data = make_pdf(
        [{"blocks": [("h", "사양"), ("p", "표 1 모델별 사양")], "table": TABLE_ROWS[:5]}],
        [[1, "사양", 1]],
    )
    ex, _ = extract(data)
    tables = [b for b in ex.parsed.blocks if b.kind == "table"]
    assert len(tables) == 1
    t = tables[0]
    assert (
        t.attrs["header"] == "모델 | 속도 | 용지"
        and t.attrs["n_rows"] == 4
        and t.attrs["n_cols"] == 3
    )
    assert t.text.split("\n")[1] == "M100 | 25 | 75" and t.attrs["title"] == "표 1 모델별 사양"
    assert not t.attrs["header_uncertain"] and t.locator.bbox is not None
    assert all(
        "M100" not in b.text for b in ex.parsed.blocks if b.kind != "table"
    )  # 셀 텍스트 중복 없음
    for a, b in t.attrs["row_ranges"]:
        assert t.text[a:b].count(" | ") == 2  # 행 구간이 정확히 한 행


def test_text_and_image_mixed_page_is_ok_and_counts_images(tmp_path):
    data = make_pdf([{"blocks": [("p", "그림이 있는 쪽의 본문입니다. " + LONG)], "image": True}])
    s, _ = run(tmp_path, {"mix.pdf": data})
    r = one(s, "mix.pdf")
    rec = r.document.pdf["pages"][0]
    assert (
        r.status is Status.OK
        and rec["images"] == 1
        and rec["status"] == "OK"
        and rec["image_area_ratio"] < 0.2
    )


def test_blank_page_vs_image_only_page_are_distinguished(tmp_path):
    data = make_pdf([SIMPLE[0], "", {"image": "full"}, SIMPLE[1]])
    s, events = run(tmp_path, {"b.pdf": data})
    r = one(s, "b.pdf")
    status = {p["page"]: (p["status"], p["reason"]) for p in r.document.pdf["pages"]}
    assert status == {
        1: ("OK", None),
        2: ("BLANK", "empty_page"),
        3: ("NEEDS_OCR", "image_only_page"),
        4: ("OK", None),
    }
    stats = r.document.pdf["page_stats"]
    assert (stats["pages_blank"], stats["pages_needs_ocr"], stats["pages_fallback_attempted"]) == (
        1,
        1,
        2,
    )
    # 일부 쪽을 얻지 못했으므로 문서는 DEGRADED + 불완전, --allow-degraded 로도 색인 보류
    assert r.status is Status.DEGRADED and {"incomplete_pages", "pages_need_ocr"} <= set(
        r.document.exclusion_reasons
    )
    s2, _ = run(tmp_path, {"b.pdf": data}, cfg(allow_degraded=True), out=tmp_path / "o2")
    assert not one(s2, "b.pdf").document.indexable
    assert {c.locators[0].page_start for c in r.chunks} == {1, 4}  # 정상 쪽만 청크
    finals = [e for e in events if e["stage"] == "page" and e["event"] == "final"]
    assert [(e["page_number"], e["status"]) for e in finals] == [
        (1, "OK"),
        (2, "SKIPPED"),
        (3, "NEEDS_OCR"),
        (4, "OK"),
    ]


def test_scanned_only_pdf_needs_ocr_and_has_no_chunks(tmp_path):
    s, _ = run(tmp_path, {"scan.pdf": make_pdf([{"image": "full"}, {"image": "full"}])})
    r = one(s, "scan.pdf")
    assert r.status is Status.NEEDS_OCR and not r.chunks and not r.document.indexable
    assert (
        "status_needs_ocr" in r.document.exclusion_reasons
        and r.document.pdf["page_stats"]["pages_needs_ocr"] == 2
    )
    assert all(p["chars"] == 0 for p in r.document.pdf["pages"])  # 추출 못한 본문을 만들지 않음


def test_all_blank_pdf_is_skipped(tmp_path):
    s, _ = run(tmp_path, {"blank.pdf": make_pdf(["", ""])})
    assert one(s, "blank.pdf").status is Status.SKIPPED and not one(s, "blank.pdf").chunks


def test_mostly_image_page_with_page_number_only_needs_ocr():
    data = make_pdf([{"blocks": [("p", "12")], "image": "full"}])
    ex, _ = extract(data)
    assert ex.pages[0].status == "NEEDS_OCR" and ex.pages[0].reason == "low_text_image_page"
    assert ex.status is Status.NEEDS_OCR  # 쓸 수 있는 쪽 없음


# ───────────────────────── 실패·보안 ─────────────────────────
def test_encrypted_pdf_is_refused_without_password_attempts(tmp_path):
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret", fontname="helv")
    data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")
    s, events = run(tmp_path, {"e.pdf": data})
    r = one(s, "e.pdf")
    assert r.status is Status.FAILED and r.error_type == "encrypted" and not r.chunks
    assert not any(e["stage"] in ("page", "extract") for e in events)  # 파서에 도달하지 않음


def test_corrupt_and_repaired_pdfs_are_not_bypassed(tmp_path):
    good = make_pdf(SIMPLE, SIMPLE_TOC)
    s, events = run(
        tmp_path,
        {
            "garbage.pdf": b"%PDF-1.4\nnot really a pdf",
            "trunc.pdf": good[: len(good) // 2],
            "tail.pdf": good[:-300],
        },
    )
    for name in ("garbage.pdf", "trunc.pdf", "tail.pdf"):
        r = one(s, name)
        assert r.status is Status.FAILED and r.error_type == "corrupt" and not r.chunks, name
    assert "pdf_repaired" in one(s, "trunc.pdf").detection.reasons
    assert not any(e["stage"] == "page" for e in events)  # 손상 파일에 대체 파서를 돌리지 않음


def test_wrong_extension_cases(tmp_path):
    data = make_pdf(SIMPLE[:1])
    s, _ = run(tmp_path, {"real.txt": data, "fake.pdf": "그냥 텍스트 파일입니다.".encode()})
    r = one(s, "real.txt")
    assert (
        r.status is Status.OK and r.detection.format == "pdf" and r.detection.ext_mismatch
    )  # 내용 우선 + 경고
    assert any(p["code"] == "EXT_MISMATCH" for p in r.document.problems)
    f = one(s, "fake.pdf")
    assert (
        f.status is Status.UNSUPPORTED
        and "extension_not_supported" in f.detection.reasons
        and not f.chunks
    )


def test_page_count_and_size_limits_are_not_bypassed(tmp_path):
    data = make_pdf([SIMPLE[0]] * 4)
    s, events = run(tmp_path, {"p.pdf": data}, cfg(limits=Limits(max_pages=2)))
    r = one(s, "p.pdf")
    assert (
        r.status is Status.FAILED
        and r.error_type == "too_large"
        and "pages>2" in r.detection.reasons
    )
    assert not any(e["stage"] in ("page", "extract") for e in events)
    s2, _ = run(tmp_path, {"p.pdf": data}, cfg(limits=Limits(max_bytes=500)), out=tmp_path / "o2")
    assert one(s2, "p.pdf").error_type == "too_large"


def test_page_char_limit_is_terminal_for_that_page():
    data = make_pdf(SIMPLE)
    f_calls: list[int] = []
    ex, log = extract(data, factories=factories(f_calls=f_calls), limits=Limits(max_page_chars=20))
    assert [p.status for p in ex.pages] == ["FAILED"] * 3 and all(
        p.reason == "limit_exceeded" for p in ex.pages
    )
    assert f_calls == []  # 처리 한도는 대체 파서로 우회하지 않는다
    assert ex.status is Status.FAILED and ex.parsed is not None and not ex.parsed.blocks


def test_pdf_dependency_missing_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    s, _ = run(tmp_path, {"d.pdf": make_pdf(SIMPLE[:1])})
    r = one(s, "d.pdf")
    assert r.status is Status.UNSUPPORTED and "dependency_missing:pymupdf" in r.detection.reasons


# ───────────────────────── Fallback ─────────────────────────
def test_primary_success_never_touches_fallback():
    built: list[int] = []
    pf, ff = factories(f_calls=built)

    def counting_fallback(d):
        built.append(-1)
        return ff(d)

    ex, _ = extract(make_pdf(SIMPLE), factories=(pf, counting_fallback))
    assert ex.status is Status.OK and built == [] and ex.stats["pages_fallback_attempted"] == 0


def test_primary_error_page_recovers_via_fallback_and_keeps_other_pages():
    p_calls, f_calls = [], []
    ex, log = extract(
        make_pdf(SIMPLE, SIMPLE_TOC),
        factories=factories({"fail": {2}}, p_calls=p_calls, f_calls=f_calls),
    )
    assert [p.status for p in ex.pages] == [
        "OK",
        "RECOVERED",
        "OK",
    ] and ex.status is Status.RECOVERED
    assert p_calls == [1, 2, 3] and f_calls == [2]  # 정상 쪽은 다시 처리하지 않는다
    p2 = ex.pages[1]
    assert (
        p2.reason == "page_error"
        and p2.extract.parser == "pdfplumber"
        and "fallback_page" in p2.flags
    )
    assert [a["status"] for a in p2.attempts] == ["failed", "ok"]
    assert "둘째 쪽의 본문입니다" in p2.extract.text and ex.stats["pages_fallback_recovered"] == 1
    ev = [(e["event"], e["status"], e["error_type"]) for e in log.events if e["page_number"] == 2]
    assert (
        ev[:4]
        == [
            ("attempt", "failed", "page_error"),
            ("fallback_switch", "switch", "page_error"),
            ("attempt", "ok", None),
            ("recovered", "RECOVERED", None),
        ]
        and ev[-1][0] == "final"
    )
    assert log.violations == []
    chunks = chunk_document("d", ex.parsed, ChunkPolicy(pdf_strategy="section"))
    assert [("recovered_page" in c.flags) for c in chunks] == [False, True, False]


def test_quality_gate_failure_triggers_fallback_and_reports_reason():
    ex, _ = extract(make_pdf(SIMPLE), factories=factories({"empty": {3}}))
    p3 = ex.pages[2]
    assert (
        p3.status == "RECOVERED"
        and p3.reason == "empty_page"
        and "셋째 쪽의 본문입니다" in p3.extract.text
    )
    assert p3.attempts[0]["error_type"] == "empty_page" and p3.attempts[1]["status"] == "ok"


def test_garbled_text_falls_back_and_picks_the_better_extraction():
    ex, _ = extract(make_pdf(SIMPLE), factories=factories({"garble": {1}}))
    assert ex.pages[0].status == "RECOVERED" and ex.pages[0].reason == "text_garbled"
    both, _ = extract(make_pdf(SIMPLE), factories=factories({"garble": {1}}, {"garble": {1}}))
    assert both.pages[0].status == "DEGRADED" and "text_garbled" in both.pages[0].flags
    assert both.degraded and both.status is Status.DEGRADED


def test_table_failure_in_both_parsers_is_degraded_but_keeps_text(tmp_path):
    data = make_pdf(
        [
            {"blocks": [("p", "표가 있을 수 있는 쪽의 본문입니다.")], "table": TABLE_ROWS[:4]},
            SIMPLE[1],
        ]
    )
    ex, _ = extract(data, factories=factories({"table_error": {1}}, {"table_error": {1}}))
    p1 = ex.pages[0]
    assert p1.status == "DEGRADED" and "table_structure_unknown" in p1.flags and p1.extract.text
    assert ex.status is Status.DEGRADED and not ex.incomplete_reasons  # 쪽은 모두 얻음
    assert all(
        b.kind != "table" for b in ex.parsed.blocks if b.locator.page_start == 1
    )  # 표 구조를 지어내지 않음
    s, _ = run(
        tmp_path,
        {"t.pdf": data},
        cfg(pdf_factories=factories({"table_error": {1}}, {"table_error": {1}})),
    )
    r = one(s, "t.pdf")
    assert (
        r.status is Status.DEGRADED
        and not r.document.indexable
        and "structure_degraded" in r.document.exclusion_reasons
    )
    s2, _ = run(
        tmp_path,
        {"t.pdf": data},
        cfg(
            allow_degraded=True, pdf_factories=factories({"table_error": {1}}, {"table_error": {1}})
        ),
        out=tmp_path / "o2",
    )
    assert one(s2, "t.pdf").document.indexable  # 쪽 손실이 없는 구조 손실만 명시적으로 허용 가능


def test_table_primary_error_recovers_tables_with_fallback():
    data = make_pdf([{"blocks": [("p", "표 본문")], "table": TABLE_ROWS[:4]}])
    ex, _ = extract(data, factories=factories({"table_error": {1}}))
    assert ex.pages[0].status == "RECOVERED" and ex.pages[0].reason == "table_extraction_failed"
    tables = [b for b in ex.parsed.blocks if b.kind == "table"]
    assert (
        len(tables) == 1
        and tables[0].attrs["extractor"] == "pdfplumber"
        and tables[0].attrs["header"]
    )


def test_all_parsers_fail_on_a_page_is_failed_and_excluded(tmp_path):
    fac = factories({"fail": {2}}, {"fail": {2}})
    ex, _ = extract(make_pdf(SIMPLE), factories=fac)
    assert [p.status for p in ex.pages] == ["OK", "FAILED", "OK"]
    assert ex.status is Status.DEGRADED and ex.incomplete_reasons == ["pages_failed"]
    s, _ = run(tmp_path, {"f.pdf": make_pdf(SIMPLE)}, cfg(allow_degraded=True, pdf_factories=fac))
    r = one(s, "f.pdf")
    assert not r.document.indexable and {"incomplete_pages", "pages_failed"} <= set(
        r.document.exclusion_reasons
    )
    assert {c.locators[0].page_start for c in r.chunks} == {1, 3}  # 정상 쪽 보존
    only, _ = extract(make_pdf(SIMPLE[:1]), factories=factories({"fail": {1}}, {"fail": {1}}))
    assert only.status is Status.FAILED and only.parsed is not None


def test_attempt_limits_and_fallback_switch_off():
    p_calls, f_calls = [], []
    pol = PdfPolicy(max_attempts_per_page=1)
    ex, _ = extract(
        make_pdf(SIMPLE), pol, factories({"fail": {2}}, p_calls=p_calls, f_calls=f_calls)
    )
    assert f_calls == [] and ex.pages[1].status == "FAILED" and not ex.pages[1].fallback_attempted
    ex2, _ = extract(make_pdf(SIMPLE), PdfPolicy(fallback_enabled=False), factories({"empty": {2}}))
    assert ex2.pages[1].status == "BLANK" and ex2.stats["pages_fallback_attempted"] == 0
    ex3, _ = extract(
        make_pdf(SIMPLE),
        factories=factories({"fail": {2}}, {"fail": {2}}, p_calls=p_calls, f_calls=f_calls),
    )
    assert (
        f_calls.count(2) == 1 and p_calls.count(2) >= 1
    )  # 쪽마다 파서는 한 번씩만(무한 재시도 없음)


def test_fallback_that_cannot_open_keeps_primary_result():
    def broken_fallback(data):
        raise RuntimeError("cannot open")

    ex, _ = extract(make_pdf(SIMPLE), factories=(lambda d: Flaky(d, empty={2}), broken_fallback))
    assert ex.pages[1].status == "BLANK" and ex.status is Status.OK


# ───────────────────────── 데이터 품질·청킹 ─────────────────────────
def test_locators_pages_and_text_identity_with_extraction(tmp_path):
    data = make_pdf(SIMPLE, SIMPLE_TOC)
    ex, _ = extract(data)
    doc = pymupdf.open(stream=data, filetype="pdf")
    for pr in ex.pages:
        expected = prod.clean_text(doc[pr.page_number - 1].get_text("text"))
        assert ex.parsed.meta["page_texts"][pr.page_number] == expected
        rect = doc[pr.page_number - 1].rect
        for b in ex.parsed.blocks:
            if b.locator.page_start == pr.page_number and b.locator.bbox:
                x0, y0, x1, y1 = b.locator.bbox
                assert 0 <= x0 <= x1 <= rect.width + 1 and 0 <= y0 <= y1 <= rect.height + 1
    s, _ = run(tmp_path, {"m.pdf": data})
    assert not [p for p in one(s, "m.pdf").document.problems if p["level"] == "error"]


def _prod_chunks(tmp: Path, data: bytes, pages: int):
    raw = tmp / "raw"
    raw.mkdir(exist_ok=True)
    (raw / "laser_ko.pdf").write_bytes(data)
    document = {
        "document_id": "laser_ko",
        "document_type": "laser_manual",
        "title": "테스트 설명서",
        "source_url": "https://example.com/manual.pdf",
        "version": "KOR 버전 0",
        "pages": pages,
        "models": ["MFC-L2805DW", "HL-L2464DW"],
        "file_name": "laser_ko.pdf",
        "sha256": hashlib.sha256(data).hexdigest(),
        "collected_at": "2026-11-20T11:33:22.932079+09:00",
    }
    return prod.create_chunks(document, raw)


def test_equivalence_with_production_page_chunking(tmp_path):
    pages = [SIMPLE[0], "", SIMPLE[1], {"image": "full"}, "마지막 쪽 text"]
    toc = [[1, "문서", 1], [2, "제1장 소개", 1], [2, "제2장 사용", 3]]
    data = make_pdf(pages, toc)
    old_chunks, old_empty = _prod_chunks(tmp_path, data, len(pages))
    ex, _ = extract(data)
    texts, sections = ex.parsed.meta["page_texts"], ex.parsed.meta["page_sections"]
    old_pages = [c.page_start for c in old_chunks]
    new_pages = sorted(texts)
    # 운영은 텍스트가 있는 쪽마다 청크 1개, 이미지 쪽도 텍스트가 없으면 빈 쪽 목록(empty)에 들어간다
    assert old_pages == [p for p in range(1, len(pages) + 1) if p not in old_empty]
    assert sorted(
        set(new_pages) | {p.page_number for p in ex.pages if p.status in ("BLANK", "NEEDS_OCR")}
    ) == list(range(1, len(pages) + 1))  # 쪽 누락 없음
    assert new_pages == old_pages  # 같은 쪽에서 본문이 추출됨(순서·1-based 번호 동일)
    for c in old_chunks:
        assert c.text == texts[c.page_start]  # 쪽별 정제 텍스트 동일
        assert c.chunk_id == f"laser_ko:p{c.page_start:04d}:0001"
        sec = sections.get(c.page_start)
        assert (c.section, c.section_path) == (sec if sec else (None, None))  # 목차·절 정보 동일
    statuses = {p.page_number: p.status for p in ex.pages}
    assert [statuses[p] for p in old_empty] == ["BLANK", "NEEDS_OCR"]  # 운영 empty 쪽을 구분해 분류
    assert sections_by_page(toc, len(pages)) == prod.sections_by_page(
        toc, len(pages)
    )  # 규칙 동일성


def test_production_pipeline_outputs_are_unchanged_by_universal_runs(tmp_path):
    data = make_pdf(SIMPLE, SIMPLE_TOC)
    before, _ = (
        _prod_chunks(tmp_path / "a", data, 3) if (tmp_path / "a").mkdir() is None else (None, None)
    )
    out_before = tmp_path / "before.jsonl"
    prod.write_jsonl(before, out_before)
    s, _ = run(tmp_path, {"m.pdf": data})
    assert one(s, "m.pdf").status is Status.OK
    after, _ = (
        _prod_chunks(tmp_path / "b", data, 3) if (tmp_path / "b").mkdir() is None else (None, None)
    )
    out_after = tmp_path / "after.jsonl"
    prod.write_jsonl(after, out_after)
    assert out_before.read_bytes() == out_after.read_bytes()  # 기존 출력 형식·청크 ID·내용 불변


def test_table_row_strategy_repeats_header_and_covers_every_row():
    data = make_pdf([{"blocks": [("p", "표 1 모델별 사양")], "table": TABLE_ROWS}])
    ex, _ = extract(data)
    policy = ChunkPolicy(target_chars=260, max_chars=400, pdf_strategy="table_row")
    chunks = chunk_document("d", ex.parsed, policy)
    tbl = [c for c in chunks if "table_row_group" in c.flags]
    assert len(tbl) >= 3
    header = "모델 | 속도 | 용지"
    assert (
        header in tbl[0].text and tbl[0].context_header is None
    )  # 첫 묶음은 원문 구간으로 헤더 포함
    for c in tbl[1:]:
        assert (
            c.context_header
            and c.context_header.endswith(header)
            and c.text.startswith(c.context_header + "\n")
        )
        assert "header_repeated" in c.flags and c.context_header.startswith(
            "표 1 모델별 사양"
        )  # 표 제목 보존
    body = "\n".join(c.text for c in tbl)
    for n in range(1, 30):
        assert (
            body.count(f"M{n}00 | {20 + 5 * n} | {50 + 25 * n}") == 1
        )  # 모든 행이 정확히 한 번, 수치 그대로
    blocks, exclude = blocks_for_validation(ex.parsed, policy)
    assert validate_chunks(blocks, chunks, policy.max_chars, exclude) == []


def test_parent_child_relationships_are_exact():
    data = make_pdf(SIMPLE, SIMPLE_TOC)
    ex, _ = extract(data)
    policy = ChunkPolicy(target_chars=300, max_chars=500, pdf_strategy="parent_child")
    chunks = chunk_document("d", ex.parsed, policy)
    parents = {c.chunk_uid: c for c in chunks if c.role == "parent"}
    kids = [c for c in chunks if c.role == "child"]
    assert len(parents) == 3 and len(kids) >= 3
    for k in kids:
        parent = parents[k.parent_uid]  # 부모가 존재
        assert parent.locators[0].page_start == k.locators[0].page_start  # 같은 쪽
        assert k.text.replace("\n\n", " ").split()[0] in parent.text  # 자식 본문은 부모 쪽에서 왔다
    for page, parent in zip((1, 2, 3), parents.values(), strict=True):
        assert parent.text == ex.parsed.meta["page_texts"][page]  # 부모 = 쪽 전체 원문
    blocks, exclude = blocks_for_validation(ex.parsed, policy)
    assert validate_chunks(blocks, chunks, 10_000, exclude) == []
    orphans = [c for c in chunks if c.role != "parent"]
    assert "CHUNK_PARENT_INVALID" in {
        p.code for p in validate_chunks(blocks, orphans, 10_000, exclude)
    }


def test_section_strategy_stays_within_pages_and_splits_by_heading():
    data = make_pdf(
        [
            {
                "blocks": [
                    ("h", "1절"),
                    ("p", "첫 절 본문. " + LONG),
                    ("h", "2절"),
                    ("p", "둘째 절 본문입니다."),
                ]
            }
        ],
        [[1, "1절", 1], [1, "2절", 1]],
    )
    ex, _ = extract(data)
    chunks = chunk_document("d", ex.parsed, ChunkPolicy(pdf_strategy="section"))
    assert [c.heading_path for c in chunks] == [("1절",), ("2절",)]
    assert all(c.locators[0].page_start == c.locators[0].page_end for c in chunks)
    assert chunks[0].text.startswith("1절\n\n첫 절 본문")  # 제목과 본문이 분리되지 않음


def test_orphan_heading_at_page_end_is_carried_to_next_page():
    data = make_pdf(
        [
            {"blocks": [("p", "앞 쪽 본문입니다."), ("h", "다음 절")], "y": {"다음 절": 700.0}},
            {"blocks": [("p", "다음 쪽 첫 본문입니다.")]},
        ],
        [[1, "다음 절", 1]],
    )
    ex, _ = extract(data)
    chunks = chunk_document("d", ex.parsed, ChunkPolicy(pdf_strategy="section"))
    carried = [c for c in chunks if "heading_carried" in c.flags]
    assert len(carried) == 1 and carried[0].text.startswith("다음 절\n\n다음 쪽 첫 본문")
    assert (carried[0].locators[0].page_start, carried[0].locators[0].page_end) == (1, 2)
    assert "다음 절" not in chunks[0].text  # 이전 쪽 청크에서 제목이 빠졌고 중복 없음
    blocks, exclude = blocks_for_validation(ex.parsed, ChunkPolicy(pdf_strategy="section"))
    assert validate_chunks(blocks, chunks, 1500, exclude) == []


def test_missing_and_duplicate_detection_vs_intentional_overlap():
    para = " ".join(f"단어{i}" for i in range(260))
    data = make_pdf([{"blocks": [("p", para)]}, SIMPLE[1]])
    ex, _ = extract(data)
    policy = ChunkPolicy(target_chars=200, max_chars=300, overlap_chars=40, pdf_strategy="section")
    chunks = chunk_document("d", ex.parsed, policy)
    blocks, exclude = blocks_for_validation(ex.parsed, policy)
    split = [c for c in chunks if "split_piece" in c.flags]
    assert len(split) >= 3 and any("overlap" in c.flags for c in split)
    assert validate_chunks(blocks, chunks, 300, exclude) == []  # 선언된 overlap 은 정상
    assert [p.code for p in validate_chunks(blocks, chunks[:-1], 300, exclude)] == [
        "COVERAGE_MISSING"
    ]
    import copy

    dup = copy.deepcopy(
        next(c for c in chunks if "split_piece" not in c.flags)
    )  # 겹침 선언 없는 청크
    dup.chunk_uid += "x"
    assert "UNINTENDED_DUPLICATE" in {
        p.code for p in validate_chunks(blocks, [*chunks, dup], 300, exclude)
    }


def test_invalid_pdf_strategy_is_rejected():
    with pytest.raises(ValueError):
        ChunkPolicy(pdf_strategy="nope")


def test_artifacts_are_reproducible_and_order_independent(tmp_path):
    files = {"a.pdf": make_pdf(SIMPLE, SIMPLE_TOC), "b.pdf": make_pdf([SIMPLE[2], "", SIMPLE[0]])}
    s1, _ = run(tmp_path, files, out=tmp_path / "o1", run_id="r-one")
    s2, _ = run(tmp_path, files, out=tmp_path / "o2", run_id="r-two")
    for name in ("chunks.jsonl", "documents.jsonl", "report.json"):
        assert (tmp_path / "o1/artifacts" / name).read_bytes() == (
            tmp_path / "o2/artifacts" / name
        ).read_bytes()
    paths = [tmp_path / "in" / n for n in reversed(list(files))]
    s3 = process_paths(paths, cfg(), tmp_path / "o3")
    assert s3.chunks_sha256 == s1.chunks_sha256 == s2.chunks_sha256
    uids = [c.chunk_uid for r in s1.results for c in r.chunks]
    assert len(set(uids)) == len(uids)


# ───────────────────────── 로깅 ─────────────────────────
def test_pdf_event_order_page_states_and_summary(tmp_path):
    data = make_pdf([SIMPLE[0], "", SIMPLE[1]])
    s, events = run(tmp_path, {"m.pdf": data})
    doc_id = one(s, "m.pdf").document.doc_id
    seq = [(e["stage"], e["event"]) for e in events if e["document_id"] == doc_id]
    assert seq[0] == ("detect", "done") and seq[-1] == ("document", "final")
    assert [x for x in seq if x[0] == "page"][:2] == [("page", "attempt"), ("page", "final")]
    order = [
        x
        for x in seq
        if x
        in {
            ("extract", "summary"),
            ("validate", "source"),
            ("chunk", "done"),
            ("validate", "chunks"),
        }
    ]
    assert order == [
        ("extract", "summary"),
        ("validate", "source"),
        ("chunk", "done"),
        ("validate", "chunks"),
    ]
    summary = next(e for e in events if e["stage"] == "extract")
    assert (
        "total=3" in summary["sanitized_error_message"]
        and "blank=1" in summary["sanitized_error_message"]
    )
    finals = {
        e["page_number"]: e["status"]
        for e in events
        if e["stage"] == "page" and e["event"] == "final"
    }
    assert finals == {1: "OK", 2: "SKIPPED", 3: "OK"}
    final = [e for e in events if e["event"] == "final" and e["stage"] == "document"][0]
    assert final["status"] == one(s, "m.pdf").status.value == "OK" and final["chunk_count"] == 2
    assert s.log_violations == 0 and all(e["run_id"] == s.run_id for e in events)


def test_failure_and_recovery_events_keep_page_numbers_and_reasons(tmp_path):
    fac = factories({"fail": {2}, "empty": {3}})
    s, events = run(tmp_path, {"m.pdf": make_pdf(SIMPLE)}, cfg(pdf_factories=fac))
    page_events = [
        (e["page_number"], e["event"], e["status"], e["error_type"], e["parser"])
        for e in events
        if e["stage"] == "page"
    ]
    assert (2, "attempt", "failed", "page_error", "pymupdf") in page_events
    assert (2, "attempt", "ok", None, "pdfplumber") in page_events
    assert (3, "attempt", "failed", "empty_page", "pymupdf") in page_events
    assert (2, "recovered", "RECOVERED", None, "pdfplumber") in page_events
    switches = [e for e in events if e["event"] == "fallback_switch"]
    assert [(e["page_number"], e["fallback_reason"]) for e in switches] == [
        (2, "page_error"),
        (3, "empty_page"),
    ]
    assert one(s, "m.pdf").status is Status.RECOVERED and one(s, "m.pdf").document.fallback_used
    assert one(s, "m.pdf").document.recovery["fallback_parser"]["name"] == "pdfplumber"


def test_logs_never_contain_pdf_text_paths_or_pii(tmp_path):
    secret = "연락처 test.user@example.com 010-1234-5678 비밀문장입니다"
    data = make_pdf([secret + " " + LONG])
    s, events = run(
        tmp_path, {"private-name.pdf": data}, cfg(pdf_factories=factories({"fail": {1}}))
    )
    raw = s.log_path.read_text(encoding="utf-8") + "".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "out" / "logs").glob("run-*.json")
    )
    for leak in (
        "test.user@example.com",
        "010-1234-5678",
        "비밀문장",
        "bob",
        "boom",
        str(tmp_path),
        "연락처",
    ):
        assert leak not in raw, leak
    r = one(s, "private-name.pdf")
    assert r.status is Status.REVIEW_REQUIRED and {"pii_suspected"} <= set(
        r.document.exclusion_reasons
    )
    assert any("pii_suspected" in c.flags for c in r.chunks) and s.log_violations == 0
    pages_json = json.dumps(r.document.pdf, ensure_ascii=False)
    assert (
        "비밀문장" not in pages_json and "test.user" not in pages_json
    )  # 쪽별 기록에는 본문이 없다


def test_report_aggregates_pdf_page_counts(tmp_path):
    files = {"a.pdf": make_pdf([SIMPLE[0], "", {"image": "full"}]), "b.pdf": make_pdf(SIMPLE[:2])}
    s, _ = run(tmp_path, files, cfg(pdf_factories=factories({"fail": {1}})))
    report = json.loads((tmp_path / "out/artifacts/report.json").read_text(encoding="utf-8"))
    totals = report["pdf"]
    assert (
        totals["pages_total"] == 5 and totals["pages_blank"] == 1 and totals["pages_needs_ocr"] == 1
    )
    assert totals["pages_fallback_attempted"] >= 3 and totals["pages_fallback_recovered"] >= 2
    rec = one(s, "b.pdf").document.pdf["pages"][0]
    assert set(rec) >= {
        "page",
        "status",
        "reason",
        "parser",
        "attempts",
        "chars",
        "blocks",
        "tables",
        "images",
        "flags",
    }


def test_run_log_is_not_overwritten(tmp_path):
    s, _ = run(tmp_path, {"m.pdf": make_pdf(SIMPLE[:1])}, run_id="fixed-1")
    first = s.log_path.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        EventLog(s.log_path, "fixed-1")
    s2, _ = run(tmp_path, {"m.pdf": make_pdf(SIMPLE[:1])}, run_id="fixed-2")
    assert s.log_path.read_text(encoding="utf-8") == first and s2.log_path != s.log_path


# ───────────────────────── CLI·비교 도구·시스템 불변 ─────────────────────────
def test_cli_pdf_options_and_strict_exit(tmp_path, capsys):
    write_pdf(tmp_path, "m.pdf", make_pdf(SIMPLE, SIMPLE_TOC))
    for strategy in ("page", "section", "table_row", "parent_child"):
        out = tmp_path / f"o-{strategy}"
        assert (
            cli.main(
                [
                    "-i",
                    str(tmp_path / "in"),
                    "-o",
                    str(out),
                    "--pdf-strategy",
                    strategy,
                    "--allow-unknown-permission",
                ]
            )
            == 0
        )
        rows = [
            json.loads(x)
            for x in (out / "artifacts/chunks.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        assert rows and {r["strategy"] for r in rows} == {
            strategy if strategy != "parent_child" else "parent_child"
        }
    capsys.readouterr()
    write_pdf(tmp_path, "scan.pdf", make_pdf([{"image": "full"}]))
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o2")]) == 0
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o3"), "--strict"]) == 1
    assert (
        cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "o4"), "--max-pages", "1"]) == 1
    )
    assert "FAILED=1" in capsys.readouterr().out  # --max-pages 1 초과 → too_large


def test_bench_compares_four_strategies_without_claiming_real_tokens():
    data, gold = bench.synthetic_manual_pdf()
    result = bench.compare_strategies(data, gold, top_k=8, base=ChunkPolicy(400, 600, 60))
    assert list(result) == ["page", "section", "table_row", "parent_child"]
    for name, m in result.items():
        assert (
            m["est_tokens_total"]["measured"] is False
            and m["est_tokens_total"]["method"] == "char_estimate_v1"
        )
        assert m["validation_errors"] == 0 and m["source_coverage"] == 1.0, name
    assert result["page"]["chunks"] == 5 and result["section"]["chunks"] > result["page"]["chunks"]
    assert (
        result["table_row"]["tables_split_across_chunks"] == 1
        and result["section"]["tables_split_across_chunks"] == 0
    )
    assert (
        result["table_row"]["duplicate_char_ratio"] > result["section"]["duplicate_char_ratio"]
    )  # 헤더 반복 비용
    assert result["parent_child"]["parent_chunks"] == 5
    assert (
        result["page"]["gold_contained"] == "5/5" and result["section"]["gold_contained"] == "5/5"
    )
    assert bench.main(["--synthetic"]) == 0


def test_operational_data_and_modules_are_untouched(tmp_path):
    root = Path(__file__).resolve().parents[1]

    def snapshot():
        return sorted(
            (str(p.relative_to(root)), p.stat().st_size)
            for p in (root / "data").rglob("*")
            if p.is_file()
        )

    before = snapshot()
    sources = {
        n: hashlib.sha256((root / n).read_bytes()).hexdigest()
        for n in (
            "src/brag/schemas.py",
            "src/brag/evaluate/metrics.py",
            "src/brag/ingest/pipeline.py",
        )
    }
    write_pdf(tmp_path, "m.pdf", make_pdf(SIMPLE, SIMPLE_TOC))
    assert cli.main(["-i", str(tmp_path / "in"), "-o", str(tmp_path / "out")]) == 0
    assert snapshot() == before  # 운영 manifest·청크·색인 폴더에 아무것도 쓰이지 않음
    after = {n: hashlib.sha256((root / n).read_bytes()).hexdigest() for n in sources}
    assert after == sources


def test_fallback_with_different_page_count_is_not_used():
    class ShortFallback(FlakyFallback):
        @property
        def page_count(self):  # 쪽 수가 달라 같은 쪽을 가리킨다고 믿을 수 없음
            return 1

    ex, _ = extract(
        make_pdf(SIMPLE), factories=(lambda d: Flaky(d, empty={2}), lambda d: ShortFallback(d))
    )
    assert ex.pages[1].status == "BLANK" and not ex.pages[1].fallback_attempted  # 대체 파서 미사용


def test_table_detection_can_be_turned_off_and_is_recorded(tmp_path):
    data = make_pdf([{"blocks": [("p", "표 본문입니다.")], "table": TABLE_ROWS[:4]}])
    on, _ = run(tmp_path, {"t.pdf": data})
    off, _ = run(
        tmp_path, {"t.pdf": data}, cfg(pdf=PdfPolicy(detect_tables=False)), out=tmp_path / "o2"
    )
    assert (
        one(on, "t.pdf").document.pdf["tables_enabled"] is True
        and one(on, "t.pdf").document.pdf["pages"][0]["tables"] == 1
    )
    r = one(off, "t.pdf")
    assert r.document.pdf["tables_enabled"] is False and r.document.pdf["pages"][0]["tables"] == 0
    assert r.status is Status.OK  # 사용자가 끈 것이므로 구조 손실로 보지 않고 설정을 기록한다
    assert (
        cli.main(
            [
                "-i",
                str(tmp_path / "in"),
                "-o",
                str(tmp_path / "o3"),
                "--no-pdf-tables",
                "--no-pdf-fallback",
                "--allow-unknown-permission",
            ]
        )
        == 0
    )
