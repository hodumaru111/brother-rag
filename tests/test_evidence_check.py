"""M9 gold_evidence ↔ PDF 자동 대조(brag.evaluate.evidence_check, scripts/check_evidence.py) 테스트.

원본 PDF 는 저장소에 없으므로 pymupdf 로 만든 작은 합성 PDF 를 쓴다 (`ingest` extra 필요, 없으면 건너뜀).
"""

import hashlib
import importlib.util
import json
import os
import unicodedata
from pathlib import Path

import pytest

pymupdf = pytest.importorskip("pymupdf")

from brag.evaluate import evidence_check as ec  # noqa: E402
from brag.evaluate.evidence_check import CheckStatus  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_evidence", ROOT / "scripts" / "check_evidence.py"
)
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)

# 쪽 1: 각주 표시(2)가 낀 문장 / 쪽 2: 모델 그룹이 둘인 표 / 쪽 3: 빈 쪽 / 쪽 4: 줄바꿈된 한글 문장
# 쪽 5: 모델 목록 두 개(MFC-T930DW 와 DCP 그룹) + DCP 절차 / 쪽 6: 모델 하나만 언급 / 쪽 7: 부정 표현
PAGES = [
    ["절전 2 약 4.1 W", "Weight 14.1 kg"],
    ["(HL-L2464DW) 128 MB", "(DCP-L2605DW/DCP-L2640DW) 256 MB"],
    [],
    ["새 드럼 유니트를 설치한 후", "드럼 카운터를 재설정해야 합니다."],
    ["MFC-T930DW", "(DCP-T730DW/DCP-T830DW)", "메뉴 및 OK를 동시에", "누릅니다."],
    ["MFC-T930DW 에서", "사용할 수 있습니다."],
    ["교체하지 않은 경우", "카운터를 재설정하지 마십시오"],
]


def _write_pdf(path: Path, pages=PAGES) -> None:
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page()
        for i, line in enumerate(lines):
            page.insert_text((72, 72 + 20 * i), line, fontname="korea")
    doc.save(path)
    doc.close()


def _item(qid, facts, evidence, answerable=True, answer=None, category="spec", models=None):
    base = {
        "qid": qid,
        "question": f"질문 {qid}",
        "category": category if answerable else "no_evidence",
        "target_models": models or ["HL-L2464DW"],
        "answerable": answerable,
        "source": "team",
        "author": "A",
    }
    if answerable:
        base |= {
            "gold_answer": answer or facts[0],
            "key_facts": facts,
            "gold_evidence": [{"document_id": d, "page": p} for d, p in evidence],
        }
    return base


def _setup(
    tmp_path: Path,
    items: list[dict],
    *,
    with_pdf: bool = True,
    bad_sha: bool = False,
    extra_doc: str | None = None,
):
    """extra_doc: 평가셋이 참조하지 않는 두 번째 문서를 manifest 에 등록 ('missing' | 'bad_sha')."""
    raw = tmp_path / "raw"
    raw.mkdir()
    pdf = raw / "laser_ko.pdf"
    if with_pdf:
        _write_pdf(pdf)
        data = pdf.read_bytes()
    else:
        data = b"missing"
    documents = [
        {
            "document_id": "laser_ko",
            "file_name": "laser_ko.pdf",
            "sha256": "0" * 64 if bad_sha else hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
            "pages": len(PAGES),
        }
    ]
    if extra_doc:
        if extra_doc == "bad_sha":
            (raw / "inkjet_ko.pdf").write_bytes(b"not the registered file")
        documents.append(
            {
                "document_id": "inkjet_ko",
                "file_name": "inkjet_ko.pdf",
                "sha256": "0" * 64,
                "size_bytes": 23,
                "pages": 1,
            }
        )
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"documents": documents}), encoding="utf-8")
    eval_path = tmp_path / "eval.jsonl"
    eval_path.write_text(
        "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + "\n", encoding="utf-8"
    )
    return manifest_path, raw, eval_path


def _run(tmp_path, items, **kw):
    manifest_path, raw, eval_path = _setup(tmp_path, items, **kw)
    return ec.run_check(manifest_path, raw, eval_path)


def _item_result(report, qid):
    return next(i for i in report.items if i.qid == qid)


def _args(manifest_path, raw, eval_path):
    return ["--manifest", str(manifest_path), "--raw-dir", str(raw), "--eval", str(eval_path)]


def _fact(tmp_path, fact, page, models=None):
    report = _run(tmp_path, [_item("T-1", [fact], [("laser_ko", page)], models=models)])
    return _item_result(report, "T-1").pages[0].facts[0]


# ───────────── 정상 근거 / 일치 ─────────────
def test_exact_match_ignores_spaces_and_newlines(tmp_path):
    items = [
        _item(
            "T-1", ["새 드럼유니트를 설치한 후 드럼 카운터를 재설정해야 합니다."], [("laser_ko", 4)]
        ),
    ]
    result = _item_result(_run(tmp_path, items), "T-1")
    assert result.status == CheckStatus.MATCH
    assert result.pages[0].facts[0].kind == "exact"


def test_footnote_digit_between_letters_is_gapped_match(tmp_path):
    result = _item_result(
        _run(tmp_path, [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]), "T-1"
    )
    assert result.status == CheckStatus.MATCH
    assert result.pages[0].facts[0].kind == "gapped"


# ───────────── 값이 바뀌는 정규화는 금지 ─────────────
@pytest.mark.parametrize(
    ("fact", "page"),
    [
        ("약 4.1 W", 2),  # 쪽 2에는 4.1 이 없음
        ("Weight 4.1 kg", 1),  # 14.1 안에서 4.1 을 찾으면 안 됨
    ],
)
def test_value_is_not_found_inside_a_larger_number(tmp_path, fact, page):
    result = _item_result(_run(tmp_path, [_item("T-1", [fact], [("laser_ko", page)])]), "T-1")
    assert result.status == CheckStatus.NO_MATCH
    assert result.pages[0].facts[0].kind in {"values", "keywords"}


def test_normalize_keeps_a_space_between_digits_and_never_merges_numbers():
    assert ec.normalize_text("2 10 W") == "2 10W"
    assert ec._find_exact(ec.normalize_text("각주 2 10 W"), "10W")
    assert not ec._find_exact("각주210W", "10W")  # 합쳐진 숫자 안에서는 찾지 않는다
    assert not ec._find_gapped("절전4.51W", "절전약4.1W")  # 숫자 안에 글자를 끼우지 않는다


def test_no_match_is_not_an_error_and_exit_code_depends_on_strict(tmp_path, capsys):
    items = [_item("T-1", ["약 999 W"], [("laser_ko", 1)])]
    args = _args(*_setup(tmp_path, items))
    assert cli.main(args) == 0
    assert "NO_MATCH" in capsys.readouterr().out
    assert cli.main([*args, "--strict"]) == 1


# ───────────── 오류 경로 ─────────────
def test_page_out_of_range_is_error(tmp_path):
    result = _item_result(_run(tmp_path, [_item("T-1", ["x"], [("laser_ko", 99)])]), "T-1")
    assert result.status == CheckStatus.ERROR
    assert "PAGE_OUT_OF_RANGE" in result.reason


def test_page_zero_is_rejected_by_schema_not_treated_as_first_page(tmp_path):
    manifest_path, raw, eval_path = _setup(tmp_path, [_item("T-1", ["x"], [("laser_ko", 1)])])
    eval_path.write_text(
        eval_path.read_text(encoding="utf-8").replace('"page": 1', '"page": 0'), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="EvalItem"):
        ec.run_check(manifest_path, raw, eval_path)


def test_missing_pdf_is_error(tmp_path):
    report = _run(tmp_path, [_item("T-1", ["약 4.1 W"], [("laser_ko", 1)])], with_pdf=False)
    assert report.documents[0].ok is False
    assert "PDF_MISSING" in report.documents[0].reason
    assert _item_result(report, "T-1").status == CheckStatus.ERROR
    assert report.has_error()


def test_sha_mismatch_is_error(tmp_path):
    report = _run(tmp_path, [_item("T-1", ["약 4.1 W"], [("laser_ko", 1)])], bad_sha=True)
    assert "PDF_SHA_MISMATCH" in report.documents[0].reason
    assert _item_result(report, "T-1").status == CheckStatus.ERROR


@pytest.mark.parametrize("extra_doc", ["missing", "bad_sha"])
def test_unreferenced_registered_pdf_problem_is_error_with_exit_code_1(tmp_path, extra_doc, capsys):
    """평가셋이 참조하지 않는 문서라도 manifest 에 등록된 PDF 가 없거나 SHA 가 다르면 ERROR 다."""
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items, extra_doc=extra_doc)
    report = ec.run_check(manifest_path, raw, eval_path)
    assert _item_result(report, "T-1").status == CheckStatus.MATCH  # 항목 자체는 정상
    assert report.documents[1].ok is False
    assert report.summary()["documents_error"] == 1
    assert report.has_error()
    assert cli.main(_args(manifest_path, raw, eval_path)) == 1
    assert "PDF 문서 검사 실패 1건" in capsys.readouterr().out


def test_unknown_document_id_is_error(tmp_path):
    result = _item_result(_run(tmp_path, [_item("T-1", ["x"], [("nope_ko", 1)])]), "T-1")
    assert result.status == CheckStatus.ERROR
    assert "UNKNOWN_DOCUMENT" in result.reason


def test_page_without_text_is_unverified(tmp_path):
    result = _item_result(_run(tmp_path, [_item("T-1", ["약 4.1 W"], [("laser_ko", 3)])]), "T-1")
    assert result.status == CheckStatus.UNVERIFIED
    assert "NO_TEXT" in result.pages[0].reason


def test_manifest_without_documents_is_input_error(tmp_path, capsys):
    manifest_path, raw, eval_path = _setup(tmp_path, [_item("T-1", ["x"], [("laser_ko", 1)])])
    manifest_path.write_text("{}", encoding="utf-8")
    assert cli.main(_args(manifest_path, raw, eval_path)) == 2
    assert "documents" in capsys.readouterr().err


# ───────────── 쪽 판정 vs 문항 판정 ─────────────
def test_page_is_match_only_when_all_facts_match_on_that_page(tmp_path):
    items = [
        _item("T-1", ["절전 약 4.1 W", "Weight 14.1 kg"], [("laser_ko", 1)]),
        _item("T-2", ["절전 약 4.1 W", "없는 문장 zzz 123 W"], [("laser_ko", 1)]),
    ]
    report = _run(tmp_path, items)
    full, part = _item_result(report, "T-1").pages[0], _item_result(report, "T-2").pages[0]
    assert (full.status, full.facts_matched, full.facts_total) == (CheckStatus.MATCH, 2, 2)
    # 사실 하나만 일치하는 쪽은 MATCH 가 아니다
    assert (part.status, part.facts_matched, part.facts_total) == (CheckStatus.PARTIAL, 1, 2)
    assert _item_result(report, "T-2").status == CheckStatus.PARTIAL
    text = ec.render_text(report)
    assert "laser_ko p1=MATCH(2/2)" in text
    assert "laser_ko p1=PARTIAL(1/2)" in text


def test_multi_page_item_can_match_while_each_page_is_only_partial(tmp_path):
    facts = ["절전 약 4.1 W", "드럼 카운터를 재설정해야 합니다."]
    item = _item("T-1", facts, [("laser_ko", 1), ("laser_ko", 4)], category="compound")
    result = _item_result(_run(tmp_path, [item]), "T-1")
    assert [p.page for p in result.pages] == [1, 4]
    # 쪽마다는 사실 2개 중 1개만 일치(PARTIAL)하지만, 사실마다 가장 좋은 결과를 모은 문항은 MATCH
    assert [p.status for p in result.pages] == [CheckStatus.PARTIAL, CheckStatus.PARTIAL]
    assert [(p.facts_matched, p.facts_total) for p in result.pages] == [(1, 2), (1, 2)]
    assert result.status == CheckStatus.MATCH
    assert (result.facts_matched, result.facts_total) == (2, 2)


def test_duplicate_gold_pages_are_checked_once(tmp_path):
    item = _item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1), ("laser_ko", 1)])
    assert len(_item_result(_run(tmp_path, [item]), "T-1").pages) == 1


def test_page_and_item_status_precedence():
    page = ec._page_status
    fact = lambda s: ec.FactResult("f", s, "k")  # noqa: E731
    assert page([fact(CheckStatus.MATCH), fact(CheckStatus.MATCH)]) == CheckStatus.MATCH
    assert page([fact(CheckStatus.MATCH), fact(CheckStatus.NO_MATCH)]) == CheckStatus.PARTIAL
    assert (
        page([fact(CheckStatus.UNVERIFIED), fact(CheckStatus.NO_MATCH)]) == CheckStatus.UNVERIFIED
    )
    assert page([fact(CheckStatus.NO_MATCH)]) == CheckStatus.NO_MATCH
    item = ec._item_status
    assert item([CheckStatus.MATCH, CheckStatus.MATCH]) == CheckStatus.MATCH
    assert item([CheckStatus.MATCH, CheckStatus.UNVERIFIED]) == CheckStatus.PARTIAL
    assert item([CheckStatus.UNVERIFIED, CheckStatus.NO_MATCH]) == CheckStatus.UNVERIFIED
    assert item([CheckStatus.NO_MATCH]) == CheckStatus.NO_MATCH


# ───────────── 모델명·표 구조 ─────────────
def test_model_value_in_grouped_table_is_unverified_not_match(tmp_path):
    result = _item_result(
        _run(tmp_path, [_item("T-1", ["HL-L2464DW 128 MB"], [("laser_ko", 2)])]), "T-1"
    )
    page = result.pages[0]
    assert page.table_structure_suspected is True
    assert page.facts[0].kind == "table_model_association"
    assert result.status == CheckStatus.UNVERIFIED  # 값 128 MB 는 있지만 모델 대응은 확인할 수 없음


def test_value_without_model_on_grouped_page_is_match_but_flagged_at_item_level(tmp_path, capsys):
    manifest_path, raw, eval_path = _setup(
        tmp_path,
        [
            _item("T-1", ["256 MB"], [("laser_ko", 2)]),
            _item("T-2", ["절전 약 4.1 W"], [("laser_ko", 1)]),
        ],
    )
    report = ec.run_check(manifest_path, raw, eval_path)
    grouped, plain = _item_result(report, "T-1"), _item_result(report, "T-2")
    assert grouped.status == CheckStatus.MATCH
    assert grouped.model_mapping_unchecked is True  # 문항 수준에 명시
    assert "MODEL_MAPPING_UNCHECKED" in grouped.reason
    assert plain.model_mapping_unchecked is False
    summary = report.summary()
    assert summary["items_model_mapping_unchecked"] == 1
    assert summary["match_items_model_mapping_unchecked"] == 1
    assert cli.main([*_args(manifest_path, raw, eval_path), "--format", "json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["items"][0]["model_mapping_unchecked"] is True
    assert printed["summary"]["match_items_model_mapping_unchecked"] == 1
    text = ec.render_text(report)
    assert "모델 대응 미확인: 1문항" in text
    assert "* 표시" in text


def test_star_legend_is_printed_only_when_a_page_is_table_like(tmp_path):
    report = _run(tmp_path, [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])])
    assert "* 표시" not in ec.render_text(report)


def _sub(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def test_model_name_only_match_is_not_evidence_for_a_model_specific_procedure(tmp_path):
    """T-026 처럼 모델별 절차가 있는 쪽: 모델명이 나온다는 이유로 내용을 확인한 것으로 보지 않는다."""
    # 쪽 5: MFC-T930DW 는 목록에만 나오고 절차는 DCP 그룹의 것 → 모델 대응을 확인할 수 없음
    mfc = _fact(_sub(tmp_path, "a"), "MFC-T930DW 메뉴 및 OK를 동시에 누름", 5)
    assert mfc.status == CheckStatus.UNVERIFIED
    assert mfc.kind == "table_model_association"
    # 쪽 6: 모델명은 있으나 설명 내용(설정 및 OK)은 없음 → 확인한 것처럼 표시하지 않음
    only = _fact(_sub(tmp_path, "b"), "MFC-T930DW 설정 및 OK를 동시에 누름", 6)
    assert only.status == CheckStatus.UNVERIFIED
    assert only.kind == "model_name_only"
    # 모델명도 설명도 없는 쪽 → NO_MATCH
    absent = _fact(_sub(tmp_path, "c"), "DCP-T730DW 설정 및 OK를 동시에 누름", 6)
    assert absent.status == CheckStatus.NO_MATCH


def test_model_only_sentence_without_content_cannot_be_compared(tmp_path):
    fact = _fact(tmp_path, "MFC-T930DW", 6)
    assert fact.kind == "models_only"
    assert fact.status == CheckStatus.UNVERIFIED


# ───────────── 설명 문구 비교: 순서·부정 ─────────────
def test_opposite_sentence_is_not_partial(tmp_path):
    fact = _fact(tmp_path, "새 드럼 유니트를 설치한 후 드럼 카운터를 재설정하지 않아도 됩니다.", 4)
    assert fact.status not in {CheckStatus.MATCH, CheckStatus.PARTIAL}


def test_reordered_sentence_is_not_partial(tmp_path):
    fact = _fact(tmp_path, "드럼 카운터를 재설정해야 합니다. 새 드럼 유니트를 설치한 후", 4)
    assert fact.status not in {CheckStatus.MATCH, CheckStatus.PARTIAL}


def test_negation_that_the_page_has_but_the_fact_lacks_is_unverified(tmp_path):
    # 문장은 거의 같지만 원문에는 "마십시오"(금지)가 있고 key_fact 에는 없다
    fact = _fact(tmp_path, "교체하지 않은 경우 카운터를 재설정하십시오", 7)
    assert fact.status == CheckStatus.UNVERIFIED
    assert fact.kind == "negation_or_limit"


def test_paraphrase_with_same_order_and_cues_is_only_partial(tmp_path):
    fact = _fact(tmp_path, "새 드럼 유니트를 설치한 후 드럼 카운터를 재설정해야 함", 4)
    assert fact.status == CheckStatus.PARTIAL  # 문장이 그대로 있는 것이 아니므로 MATCH 가 아니다
    assert fact.kind == "keywords"


def test_value_with_a_description_that_is_not_on_the_page_is_unverified(tmp_path):
    # 숫자 4.1 W 는 쪽 1에 있지만 설명("프린터 소음 레벨")은 없다
    fact = _fact(tmp_path, "프린터 소음 레벨 약 4.1 W", 1)
    assert fact.status == CheckStatus.UNVERIFIED
    assert fact.kind == "values_without_description"


# ───────────── 값 후보: 한 글자 단위 ─────────────
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("250 개요 설명", ["250"]),  # '개' 는 단위가 아니라 "개요"의 글자
        ("2 장치를 켠다", ["2"]),
        ("3번째 단계", ["3"]),
        ("250개", ["250개"]),
        ("5분 간격", ["5분"]),
        ("최대 80매입니다", ["80매"]),
        ("30 비트 컬러", ["30비트"]),
        ("약 4.1 W", ["4.1W"]),
        ("HL-L2464DW 128 MB", ["128MB"]),  # 모델명 안의 숫자는 값이 아님
    ],
)
def test_extract_values_does_not_read_one_character_words_as_units(text, expected):
    assert [v.raw for v in ec.extract_values(text)] == expected


def test_description_of_removes_models_and_values_only():
    assert ec.description_of("HL-L2464DW 최대 절전 약 0.6 W") == "최대절전약"


# ───────────── 근거 없는 문항 / 참고 정보 ─────────────
def test_answerable_false_item_is_not_checked_and_needs_no_pdf(tmp_path):
    item = _item("T-1", [], [], answerable=False)
    report = _run(tmp_path, [item], with_pdf=False)
    result = _item_result(report, "T-1")
    assert result.checked is False
    assert result.status == CheckStatus.UNVERIFIED
    assert "NO_GOLD_EVIDENCE" in result.reason
    assert report.summary()["items_without_gold_evidence"] == 1


def test_answer_values_are_reported_but_do_not_decide_status(tmp_path):
    answer = "절전은 약 4.1 W, 대기는 43 W입니다"
    item = _item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)], answer=answer)
    result = _item_result(_run(tmp_path, [item]), "T-1")
    assert result.status == CheckStatus.MATCH
    assert "43W" in result.answer_values["missing"]


# ───────────── 원본 미변경 / 출력 파일 보호 / JSON ─────────────
def test_pdf_and_eval_files_are_not_modified(tmp_path):
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    watched = [raw / "laser_ko.pdf", eval_path, manifest_path]
    before = [(p.read_bytes(), os.stat(p).st_mtime_ns) for p in watched]
    ec.run_check(manifest_path, raw, eval_path)
    assert cli.main(_args(manifest_path, raw, eval_path)) == 0
    after = [(p.read_bytes(), os.stat(p).st_mtime_ns) for p in watched]
    assert before == after


def test_cli_json_output_and_new_out_file(tmp_path, capsys):
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    out = tmp_path / "result.json"
    code = cli.main([*_args(manifest_path, raw, eval_path), "--format", "json", "--out", str(out)])
    assert code == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == json.loads(out.read_text(encoding="utf-8"))
    assert printed["summary"]["items"]["MATCH"] == 1
    page = printed["items"][0]["pages"][0]
    assert (page["facts_matched"], page["facts_total"]) == (1, 1)
    assert printed["items"][0]["facts_total"] == 1
    assert "정답" in printed["disclaimer"]
    assert list(tmp_path.glob(".*.tmp")) == []  # 임시 파일이 남지 않는다


@pytest.mark.parametrize("extra_doc", [None, "missing"])
def test_json_has_no_absolute_user_paths(tmp_path, capsys, extra_doc):
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items, extra_doc=extra_doc)
    cli.main([*_args(manifest_path, raw, eval_path), "--format", "json"])
    printed = capsys.readouterr().out
    forms = {
        str(tmp_path),
        str(tmp_path).replace("\\", "\\\\"),
        tmp_path.as_posix(),
        str(Path.home()),
    }
    assert not [form for form in forms if form in printed]
    data = json.loads(printed)
    assert data["inputs"]["manifest"] == "manifest.json"
    assert data["inputs"]["eval"] == "eval.jsonl"
    assert data["inputs"]["raw_dir"] == "raw"


def test_out_refuses_existing_file_and_keeps_its_contents(tmp_path, capsys):
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    base = _args(manifest_path, raw, eval_path)
    victim = tmp_path / "chunks_like.jsonl"
    victim.write_text("PRECIOUS", encoding="utf-8")
    assert cli.main([*base, "--out", str(victim)]) == 2
    assert victim.read_text(encoding="utf-8") == "PRECIOUS"
    assert "덮어쓰지" in capsys.readouterr().err
    # 입력 파일(평가셋·manifest·PDF)도 같은 이유로 거부된다
    for protected in (eval_path, manifest_path, raw / "laser_ko.pdf"):
        before = protected.read_bytes()
        assert cli.main([*base, "--out", str(protected)]) == 2
        assert protected.read_bytes() == before


def test_out_refuses_directory_and_missing_parent_and_pdf_folder(tmp_path, capsys):
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    base = _args(manifest_path, raw, eval_path)
    assert (
        cli.main([*base, "--out", str(tmp_path)]) == 2
    )  # 디렉터리: traceback 이 아니라 종료 코드 2
    assert "디렉터리" in capsys.readouterr().err
    assert cli.main([*base, "--out", str(tmp_path / "new" / "x.json")]) == 2
    assert not (tmp_path / "new").exists()  # 부모 폴더를 만들지 않는다
    assert cli.main([*base, "--out", str(raw / "result.json")]) == 2  # 원본 PDF 폴더
    assert not (raw / "result.json").exists()


def test_out_file_created_during_the_run_is_not_overwritten(tmp_path, monkeypatch, capsys):
    """검사 이후 쓰기 전에 같은 이름의 파일이 생겨도 덮어쓰지 않고 종료 코드 2 (원자적 `os.link`)."""
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    out = tmp_path / "result.json"
    real_link = cli.os.link

    def racing_link(src, dst):
        Path(dst).write_text("RACE", encoding="utf-8")
        real_link(src, dst)

    monkeypatch.setattr(cli.os, "link", racing_link)
    assert cli.main([*_args(manifest_path, raw, eval_path), "--out", str(out)]) == 2
    assert "결과 파일을 쓸 수 없습니다" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == "RACE"
    assert list(tmp_path.glob(".*.tmp")) == []  # 임시 파일도 지운다


def test_pdf_that_disappears_after_the_check_is_a_data_error_not_an_input_error(
    tmp_path, monkeypatch, capsys
):
    items = [_item("T-1", ["절전 약 4.1 W"], [("laser_ko", 1)])]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    calls = []
    real_sha = ec.sha256_of

    def vanishing(path):
        if Path(path).suffix == ".pdf":
            calls.append(path)
            if len(calls) > 1:  # 검사 도중 읽은 뒤, 사후 해시 확인 때 사라짐
                raise FileNotFoundError(path)
        return real_sha(path)

    monkeypatch.setattr(ec, "sha256_of", vanishing)
    assert cli.main(_args(manifest_path, raw, eval_path)) == 1  # 입력 오류(2)가 아니다
    assert "PDF_UNREADABLE_AFTER_CHECK" in capsys.readouterr().out


def test_cli_exit_codes_and_options(tmp_path, capsys):
    items = [
        _item("T-1", ["x"], [("laser_ko", 99)]),
        _item("T-2", ["절전 약 4.1 W"], [("laser_ko", 1)]),
    ]
    manifest_path, raw, eval_path = _setup(tmp_path, items)
    base = _args(manifest_path, raw, eval_path)
    assert cli.main(base) == 1  # ERROR(잘못된 쪽)
    capsys.readouterr()
    assert cli.main([*base, "--qid", "T-2", "--verbose"]) == 0  # 선택한 문항만, 사실별 결과까지
    shown = capsys.readouterr().out
    assert "T-2" in shown and "T-1" not in shown
    assert "gapped" in shown
    assert cli.main([*base, "--qid", "T-404"]) == 2  # 없는 qid
    assert cli.main(["--manifest", str(tmp_path / "none.json"), "--eval", str(eval_path)]) == 2
    eval_path.write_text("not json\n", encoding="utf-8")
    assert cli.main(base) == 2  # 평가셋 형식 오류
    assert "EvalItem" in capsys.readouterr().err


# ───────────── 이름·소스 위생 ─────────────
def test_check_status_does_not_clash_with_run_status():
    from brag.schemas import Status as RunStatus

    assert ec.CheckStatus is not RunStatus
    assert not hasattr(ec, "Status")
    assert {s.value for s in ec.CheckStatus} == {
        "MATCH",
        "PARTIAL",
        "NO_MATCH",
        "UNVERIFIED",
        "ERROR",
    }


def test_sources_contain_no_invisible_format_characters():
    files = [
        ROOT / "src" / "brag" / "evaluate" / "evidence_check.py",
        ROOT / "scripts" / "check_evidence.py",
        ROOT / "docs" / "EVIDENCE_CHECK.md",
        Path(__file__),
    ]
    for path in files:
        text = path.read_text(encoding="utf-8")
        hidden = sorted({f"U+{ord(c):04X}" for c in text if unicodedata.category(c) == "Cf"})
        assert hidden == [], f"{path.name} 에 보이지 않는 문자가 있음: {hidden}"


def test_normalize_removes_invisible_characters_without_touching_values():
    assert ec.normalize_text("절" + chr(0x200B) + "전" + chr(0xFEFF) + " 4.1 W") == "절전4.1W"
