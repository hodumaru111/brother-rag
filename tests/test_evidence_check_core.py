"""M9 검사기의 순수 함수·CLI 회귀 테스트 (pymupdf·PDF 없이 실행된다).

PR #47 리뷰(C): 모델 코드 인식은 공용 `brag.models.extract_models / in_scope_codes` 를 써야 하고
(AGENTS.md), 공백·소문자 표기(`DCP T830DW`, `dcp-t830dw`)에서도 `table_structure_suspected` 와
`model_mapping_unchecked` 판정이 줄어들면 안 된다.
"""

import errno
import importlib.util
import json
from pathlib import Path

import pytest

from brag import models as brag_models
from brag.evaluate import evidence_check as ec
from brag.evaluate.evidence_check import CheckStatus
from brag.schemas import EvalItem

SPEC = importlib.util.spec_from_file_location(
    "check_evidence", Path(__file__).resolve().parents[1] / "scripts" / "check_evidence.py"
)
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


# ───────────── 모델 표기: 공용 함수 기반 ─────────────
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("DCP-T830DW 최대 80매", ["DCP-T830DW"]),  # 정상 정규화 코드
        ("DCP T830DW 최대 80매", ["DCP-T830DW"]),  # 공백 표기
        ("dcp-t830dw 최대 80매", ["DCP-T830DW"]),  # 소문자 표기
        ("dcp t830dw / mfc t930dw", ["DCP-T830DW", "MFC-T930DW"]),
        ("DCP-T830DW 와 DCP-T830DW", ["DCP-T830DW"]),  # 중복 없음
        ("절전 모드 소비 전력은 약 4.1 W 입니다", []),  # 모델 코드가 없는 일반 문장
        (
            "HL-L2464DW 와 HL-L2480DW 비교",
            ["HL-L2464DW", "HLL2480DW"],
        ),  # 범위 밖 모델은 표기 키로 구분
    ],
)
def test_model_keys_follow_the_shared_extractor(text, expected):
    assert ec.model_keys(text) == expected
    in_scope = [k for k in ec.model_keys(text) if k in brag_models.TARGET_MODELS]
    assert in_scope == brag_models.in_scope_codes(text)  # 대상 모델은 공용 in_scope_codes 와 같다


def test_module_has_no_private_model_regex():
    source = Path(ec.__file__).read_text(encoding="utf-8")
    assert "_MODEL" not in source and "(?:DCP|MFC|HL)" not in source
    assert not hasattr(ec, "extract_models")  # 공용 이름을 다른 뜻으로 다시 만들지 않는다


def test_model_names_never_leak_into_values_or_description():
    for model in ("DCP-T830DW", "DCP T830DW", "dcp-t830dw"):
        assert [v.raw for v in ec.extract_values(f"{model} 최대 80매")] == ["80매"]
        assert ec.description_of(f"{model} 최대 80매") == "최대"
    assert [v.raw for v in ec.extract_values("dcp-t830dw 와 DCP T830DW 128 MB")] == [
        "128MB"
    ]  # 표기가 달라도 모두 가림


# ───────────── table_structure_suspected ─────────────
@pytest.mark.parametrize(
    ("raw", "suspected"),
    [
        ("(DCP-T830DW/DCP-T835DW)\n80매\n(MFC-T930DW)\n50매", True),  # 정상 코드, 목록 둘
        ("(DCP T830DW/DCP T835DW)\n80매\n(MFC T930DW)\n50매", True),  # 공백 표기 (옛 정규식은 놓침)
        (
            "(dcp-t830dw/dcp-t835dw)\n80매\n(mfc-t930dw)\n50매",
            True,
        ),  # 소문자 표기 (옛 정규식은 놓침)
        ("(HL-L2464DW)\n128 MB\n(HL-L2480DW)\n256 MB", True),  # 대상 모델과 범위 밖 모델이 섞임
        ("(HL-L2480DW)\n128 MB\n(DCP-L2680DW)\n256 MB", True),  # 범위 밖 모델끼리도 목록이 둘
        ("관련 모델: DCP-T830DW/\nDCP-T835DW\n절차 1단계", False),  # 줄바꿈된 한 목록 = 한 그룹
        ("(DCP-T830DW)\n80매\n(DCP-T830DW)\n50매", False),  # 같은 목록의 반복
        ("절전 약 4.1 W\n대기 약 43 W", False),  # 모델 코드가 없는 일반 쪽
    ],
)
def test_table_structure_detection_counts_groups_regardless_of_spelling(raw, suspected):
    assert ec.PageText.build(raw).table_structure_suspected is suspected


def test_wrapped_list_is_one_group_but_distinct_lists_are_separate():
    wrapped = "(DCP-T530DW/DCP-T535DW/\nDCP-T536DW/DCP-T730DW)"
    assert ec.PageText.build(wrapped).groups == 1
    assert ec.PageText.build(wrapped + "\n(MFC-T930DW)").groups == 2


# ───────────── 쪽·사실 판정에서의 모델 표기 ─────────────
def _fact(fact: str, raw: str):
    return ec.evaluate_fact(fact, ec.PageText.build(raw))


@pytest.mark.parametrize("spelling", ["DCP-T830DW", "DCP T830DW", "dcp-t830dw"])
def test_fact_model_is_found_on_the_page_whatever_the_spelling(spelling):
    result = _fact("DCP-T830DW 다용도 용지함 최대 80매", f"{spelling} 다용도 용지함에는 최대 80매")
    assert result.models_found == ["DCP-T830DW"] and result.models_missing == []
    assert result.status != CheckStatus.NO_MATCH


@pytest.mark.parametrize("spelling", ["DCP T830DW", "dcp-t830dw"])
def test_variant_spellings_on_a_multi_group_page_are_not_a_confirmed_match(spelling):
    raw = f"({spelling}/DCP-T835DW)\n다용도 용지함 최대 80매\n(MFC-T930DW)\n최대 50매"
    result = _fact("DCP-T830DW 다용도 용지함 최대 80매", raw)
    assert result.status == CheckStatus.UNVERIFIED and result.kind == "table_model_association"


def test_other_models_on_the_page_are_not_mistaken_for_the_facts_model():
    result = _fact("DCP-T830DW 최대 80매", "MFC-T930DW 최대 80매")
    assert result.models_found == [] and result.models_missing == ["DCP-T830DW"]


def test_sentence_without_model_code_does_not_trigger_model_logic():
    result = _fact("절전 약 4.1 W", "(DCP-T830DW)\n절전 2 약 4.1 W\n(MFC-T930DW)\n대기 약 43 W")
    assert (
        result.status == CheckStatus.MATCH
        and result.models_found == []
        and result.models_missing == []
    )


# ───────────── model_mapping_unchecked (항목 단위) ─────────────
def _item(qid: str, facts: list[str], models=("DCP-T830DW",)) -> EvalItem:
    return EvalItem(
        qid=qid, question="q", category="spec", target_models=list(models), answerable=True,
        key_facts=facts, source="team", gold_evidence=[{"document_id": "inkjet_ko", "page": 1}],
    )  # fmt: skip


class FakePdfs:
    def __init__(self, raw: str):
        self.raw = raw

    def text(self, document_id, page):
        return ec.PageText.build(self.raw)


DOCS = {
    "inkjet_ko": ec.DocumentStatus(
        "inkjet_ko", "inkjet_ko.pdf", True, pdf_pages=3, manifest_pages=3
    )
}


@pytest.mark.parametrize(
    ("raw", "unchecked"),
    [
        ("(DCP T830DW)\n최대 80매\n(MFC T930DW)\n최대 50매", True),  # 공백 표기여도 표시된다
        ("(dcp-t830dw)\n최대 80매\n(mfc-t930dw)\n최대 50매", True),
        ("최대 80매\n최대 50매", False),  # 모델 코드가 없는 쪽
    ],
)
def test_model_mapping_unchecked_flag_survives_spelling_variants(raw, unchecked):
    result = ec.check_item(_item("T-1", ["최대 80매"]), DOCS, FakePdfs(raw))
    assert result.model_mapping_unchecked is unchecked


# ───────────── 중복 key_fact · 본문 누출 · JSON ─────────────
def test_duplicate_key_facts_are_counted_the_same_way_everywhere():
    result = ec.check_item(
        _item("T-1", ["절전 약 4.1 W", "절전 약 4.1 W"]), DOCS, FakePdfs("절전 2 약 4.1 W")
    )
    page = result.pages[0]
    assert (result.facts_total, result.facts_matched) == (2, 2)
    assert (page.facts_total, page.facts_matched) == (2, 2)
    assert result.fact_best == [
        {"fact": "절전 약 4.1 W", "status": "MATCH"},
        {"fact": "절전 약 4.1 W", "status": "MATCH"},
    ]


def test_output_never_contains_page_body_text_and_json_has_schema_version():
    body = "PAGE-BODY-MARKER-4471"
    pdfs = FakePdfs(f"{body}\n절전 2 약 4.1 W\n(DCP-T830DW)\n(MFC-T930DW)")
    items = [ec.check_item(_item("T-1", ["절전 약 4.1 W", "존재하지 않는 문장 zzz"]), DOCS, pdfs)]
    report = ec.Report(inputs={"eval": "eval.jsonl"}, documents=list(DOCS.values()), items=items)
    data = report.to_dict()
    assert data["schema_version"] == ec.SCHEMA_VERSION == 1 and next(iter(data)) == "schema_version"
    assert body not in json.dumps(data, ensure_ascii=False)
    assert body not in ec.render_text(report, verbose=True)


# ───────────── 종료 코드: 데이터 ERROR(1) / 입력 오류(2) / 내부 오류(3) ─────────────
@pytest.fixture
def inputs(tmp_path):
    (tmp_path / "raw").mkdir()
    (tmp_path / "m.json").write_text("{}", encoding="utf-8")
    (tmp_path / "e.jsonl").write_text("", encoding="utf-8")
    return [
        "--manifest",
        str(tmp_path / "m.json"),
        "--raw-dir",
        str(tmp_path / "raw"),
        "--eval",
        str(tmp_path / "e.jsonl"),
    ]


def test_unexpected_exception_is_internal_error_3_not_data_error_1(inputs, monkeypatch, capsys):
    def boom(*args, **kwargs):
        raise ZeroDivisionError("bug")

    monkeypatch.setattr(cli, "run_check", boom)
    assert cli.main(inputs) == 3
    assert "내부 오류(ZeroDivisionError)" in capsys.readouterr().err


def test_data_error_is_1_and_expected_input_problems_are_2(inputs, monkeypatch):
    bad_doc = ec.DocumentStatus("d", "d.pdf", False, reason="PDF_MISSING: d.pdf")
    monkeypatch.setattr(
        cli, "run_check", lambda *a, **k: ec.Report(inputs={}, documents=[bad_doc], items=[])
    )
    assert cli.main(inputs) == 1

    def missing_dependency(*args, **kwargs):
        raise RuntimeError("pymupdf 가 필요합니다")

    monkeypatch.setattr(cli, "run_check", missing_dependency)
    assert cli.main(inputs) == 2


# ───────────── --out 의 원자적 새 파일 쓰기 ─────────────
def test_write_new_file_creates_the_file_and_leaves_no_temp(tmp_path):
    out = tmp_path / "result.json"
    cli.write_new_file(out, "한글 내용\n")
    assert out.read_text(encoding="utf-8") == "한글 내용\n"
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_new_file_refuses_an_existing_file_without_touching_it(tmp_path):
    out = tmp_path / "result.json"
    out.write_text("KEEP", encoding="utf-8")
    with pytest.raises(FileExistsError):
        cli.write_new_file(out, "NEW")
    assert out.read_text(encoding="utf-8") == "KEEP" and list(tmp_path.glob(".*.tmp")) == []


def test_file_created_between_the_check_and_the_write_is_not_overwritten(
    tmp_path, monkeypatch, capsys
):
    """검사(`exists()`)와 쓰기 사이에 생긴 파일: `os.link` 가 원자적으로 거부한다 (PR #47 리뷰)."""
    out = tmp_path / "result.json"
    real_link = cli.os.link

    def racing_link(src, dst):
        Path(dst).write_text("RACE", encoding="utf-8")  # 다른 프로세스가 먼저 만든 파일
        real_link(src, dst)

    monkeypatch.setattr(cli.os, "link", racing_link)
    with pytest.raises(FileExistsError):
        cli.write_new_file(out, "NEW")
    assert out.read_text(encoding="utf-8") == "RACE" and list(tmp_path.glob(".*.tmp")) == []


def test_falls_back_to_exclusive_create_when_hard_links_are_unsupported(tmp_path, monkeypatch):
    def no_links(src, dst):
        raise OSError(errno.ENOTSUP, "hard links not supported")

    monkeypatch.setattr(cli.os, "link", no_links)
    out = tmp_path / "result.json"
    cli.write_new_file(out, "NEW")
    assert out.read_text(encoding="utf-8") == "NEW" and list(tmp_path.glob(".*.tmp")) == []
    with pytest.raises(FileExistsError):  # 대체 경로도 기존 파일을 덮어쓰지 않는다
        cli.write_new_file(out, "AGAIN")
    assert out.read_text(encoding="utf-8") == "NEW"


def test_failure_while_writing_leaves_no_partial_or_temp_file(tmp_path, monkeypatch):
    out = tmp_path / "result.json"
    with pytest.raises(UnicodeEncodeError):
        cli.write_new_file(out, "lone surrogate: " + chr(0xD800))  # utf-8 로 쓸 수 없는 문자
    assert not out.exists() and list(tmp_path.glob(".*.tmp")) == []

    def no_links(src, dst):
        raise OSError(errno.ENOTSUP, "hard links not supported")

    real_open = open

    class FailingFile:  # 파일은 만들어졌지만 쓰는 도중 실패하는 핸들
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()
            return False

        def write(self, text):
            raise OSError("disk full")

    def failing_open(path, mode="r", *args, **kwargs):  # 대체 경로에서 쓰는 도중 실패
        handle = real_open(path, mode, *args, **kwargs)
        return FailingFile(handle) if Path(path) == out else handle

    monkeypatch.setattr(cli.os, "link", no_links)
    monkeypatch.setattr("builtins.open", failing_open)
    with pytest.raises(OSError, match="disk full"):
        cli.write_new_file(out, "NEW")
    monkeypatch.undo()
    assert not out.exists() and list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.parametrize("kind", ["file", "dir", "no_parent", "raw_dir"])
def test_check_out_path_rejects_unsafe_targets(tmp_path, kind):
    raw = tmp_path / "raw"
    raw.mkdir()
    (tmp_path / "exists.json").write_text("x", encoding="utf-8")
    target = {
        "file": tmp_path / "exists.json",
        "dir": tmp_path,
        "no_parent": tmp_path / "nope" / "out.json",
        "raw_dir": raw / "out.json",
    }[kind]
    assert cli.check_out_path(target, raw)
    assert cli.check_out_path(tmp_path / "fresh.json", raw) is None
