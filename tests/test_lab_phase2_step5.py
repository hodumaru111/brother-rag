"""STEP5 synthetic fixtures only: no actual FMT responses or real Gold approval."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace

import pytest
from lab_helpers import no_network  # noqa: F401
from test_lab_phase2_step1 import corpus as make_corpus

from brag.evaluate.lab.corpus import EvidenceReference
from brag.evaluate.lab.diagnostic_sets import (
    DiagnosticSet,
    _row,
    diagnostic_score,
    evidence_component,
    fact_coverage,
    parse_fmt_pdf,
)
from brag.evaluate.lab.document_structure import CAPABILITY_TAGS, DocumentStructure, StructureNode
from brag.evaluate.lab.format_checks import FormatResult, FormatSpec, check_format
from brag.evaluate.lab.materials import ImportPolicy, MaterialStore


@pytest.mark.parametrize(
    "kind,answer,ok",
    [
        ("path", "A > B > C", True),
        ("path", "A >> C", False),
        ("numbered", "1. A\n2. B", True),
        ("numbered", "1. A\n3. C", False),
        ("numbered", "2. A\n3. B", False),
        ("numbered", "A\nB", False),
        ("bullets", "- A\n- B", True),
        ("bullets", "- A\n-", False),
        ("one_line", "값: 20", True),
        ("one_line", "값: ", False),
        ("one_line", "값: 20\n설명", False),
        ("json", '{"a":1}', True),
        ("json", "[1,2]", False),
        ("json", '{"a":1,"a":2}', False),
        ("json", '{"a":NaN}', False),
        ("table", "|A|B|\n|---|---|\n|1|2|", True),
        ("table", "|A|B|\n|1|2|", False),
        ("table", "|A|B|\n|---|---|\n|1|2|3|", False),
        ("free_text", "단순 합성 서술", True),
    ],
)
def test_answer_formats(kind, answer, ok):
    assert check_format(answer, FormatSpec(kind)).ok is ok


def test_path_line_requirement_is_explicit():
    assert check_format("A >\n B", FormatSpec("path")).ok
    assert not check_format("A >\n B", FormatSpec("path", one_line=True)).ok


@pytest.mark.parametrize("value,ok", [(1, True), (True, False), ("1", False), (None, False)])
def test_json_key_types(value, ok):
    s = FormatSpec("json", required_keys=("count",), key_types=(("count", "integer"),))
    assert check_format(json.dumps({"count": value}), s).ok is ok
    assert not check_format("{}", s).ok


def test_code_fence_policy():
    text = '```json\n{"a":1}\n```'
    assert check_format(text, FormatSpec("json")).ok is None
    assert check_format(text, FormatSpec("json", allow_code_fence=True)).ok
    assert not check_format(text, FormatSpec("json", allow_code_fence=False)).ok


def test_table_required_columns_and_extra_sentence():
    answer = "|모델|값|\n|---|---|\n|가상|1|\n두 값은 다릅니다."
    assert not check_format(answer, FormatSpec("table", required_columns=("모델", "값"))).ok
    assert check_format(
        answer, FormatSpec("table", required_columns=("모델", "값"), allow_extra_text=True)
    ).ok
    assert not check_format(
        answer, FormatSpec("table", required_columns=("missing",), allow_extra_text=True)
    ).ok


def test_source_and_enhanced_rules_stay_separate():
    s = FormatSpec("table")
    a = "|a|\n|b|"
    assert check_format(a, s, enhanced=False).ok
    assert not check_format(a, s).ok
    s = FormatSpec("json", required_keys=("a",))
    a = '{"a":1,"a":2}'
    assert check_format(a, s, enhanced=False).ok
    assert not check_format(a, s).ok
    assert check_format("합성", FormatSpec("free_text"), enhanced=False).ok is None


@pytest.mark.parametrize(
    "fact,fmt,evidence,expected",
    [(1, 1, 1, 100), (0, 1, 1, 50), (1, 0, 1, 80), (0.5, 1, 0.5, 60), (None, 1, 1, None)],
)
def test_fmt_weights(fact, fmt, evidence, expected):
    v = diagnostic_score(
        fact_score=fact,
        source_format_score=fmt,
        evidence_score=evidence,
        enhanced=FormatResult(False),
    )
    assert v["diagnostic_score"] == expected
    assert v["policy"] == "FMT20_ONLY_NOT_OFFICIAL"
    assert not v["enhanced_changes_original_score"]


def test_unknown_status_and_evidence_are_not_invented():
    assert evidence_component((("doc", 2),), (("doc", 2),)) == 1
    assert evidence_component((("doc", 3),), (("doc", 2),)) == 0.5
    assert evidence_component((("other", 2),), (("doc", 2),)) is None
    assert evidence_component((), (("doc", 2), ("doc", 3))) is None
    assert (
        diagnostic_score(
            fact_score=1,
            source_format_score=1,
            evidence_score=1,
            enhanced=FormatResult(True),
            status="error",
        )["diagnostic_score"]
        is None
    )
    with pytest.raises(ValueError):
        diagnostic_score(
            fact_score=True, source_format_score=1, evidence_score=1, enhanced=FormatResult(True)
        )


def test_fact_matching_is_separate_heuristic():
    assert fact_coverage("10", ("1",))["score"] == 0
    assert fact_coverage("값: 128 MB", ("128 MB",))["score"] == 1
    assert fact_coverage("지원하지 않음", ("지원",))["score"] is None


@pytest.fixture
def graph_data():
    co = make_corpus.__wrapped__()
    d = co.documents[0]
    m = (d.applicable_models[0],)
    ref = EvidenceReference(d.document_id, d.document_sha256, 3)
    nodes = (
        StructureNode("a", "유지보수", None, 0, ref, m, True),
        StructureNode("b", "청소", "a", 0, ref, m, True),
        StructureNode("c", "설정", None, 1, ref, m, True),
        StructureNode("d", "청소", "c", 0, ref, m, True),
        StructureNode("e", "교체", "a", 1, ref, m, True),
    )
    return co, d, m, ref, nodes


def test_hierarchy_is_exact_and_duplicate_titles_have_distinct_parents(graph_data):
    co, d, m, ref, nodes = graph_data
    g = DocumentStructure(co, nodes, printed_offsets={d.document_id: 2})
    assert g.check_path("유지보수 > 청소", "b", models=m)["status"] == "PASS"
    assert g.check_path("설정 > 청소", "b", models=m)["status"] == "FAIL"
    assert g.check_path("설정 > 청소", "d", models=m)["status"] == "PASS"
    assert g.printed_page("b") == 1
    assert g.check_order(["청소", "교체"], ("b", "e"), models=m)["status"] == "PASS"
    assert g.check_order(["교체", "청소"], ("b", "e"), models=m)["status"] == "FAIL"


def test_unverified_structure_not_verified_by_title(graph_data):
    co, d, m, ref, nodes = graph_data
    nodes = (replace(nodes[0], source_verified=False), *nodes[1:])
    g = DocumentStructure(co, nodes, printed_offsets={})
    assert g.check_path("유지보수 > 청소", "b", models=m)["status"] == "REVIEW_REQUIRED"


@pytest.mark.parametrize("bad", ["cycle", "missing_parent", "model", "duplicate_order"])
def test_bad_hierarchy_blocked(graph_data, bad):
    co, d, m, ref, nodes = graph_data
    nodes = list(nodes)
    if bad == "cycle":
        nodes[0] = replace(nodes[0], parent_id="b")
    if bad == "missing_parent":
        nodes[1] = replace(nodes[1], parent_id="none")
    if bad == "model":
        nodes[1] = replace(nodes[1], applicable_models=(d.applicable_models[1],))
    if bad == "duplicate_order":
        nodes[4] = replace(nodes[4], order=0)
    with pytest.raises(ValueError):
        DocumentStructure(co, tuple(nodes), printed_offsets={})


@pytest.fixture
def store(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    policy = ImportPolicy((source,), 100000, 100, 25)
    return MaterialStore(tmp_path / "registry", policy), source


@pytest.mark.parametrize(
    "ext,content",
    [
        (".json", '{"x":1}'),
        (".jsonl", '// comment\n{"x":1}\n'),
        (".csv", "a,b\n1,2\n"),
        (".md", "# Title\nText"),
        (".txt", "Plain text"),
    ],
)
def test_material_types_and_no_authority(store, ext, content):
    registry, source = store
    p = source / ("source" + ext)
    p.write_text(content, encoding="utf-8")
    v = registry.register(
        p,
        purpose="curriculum_strategy",
        origin="SELF_AUTHORED_NON_HIDDEN",
        source_id="fixture",
        version="1",
    )
    assert not v["gold_approved"] and not v["corpus_active"] and not v["execution_allowed"]
    assert v["extraction"]["preview"] and len(registry.list_materials()) == 1
    with pytest.raises(ValueError, match="duplicate"):
        registry.register(
            p,
            purpose="gold_evidence",
            origin="SELF_AUTHORED_NON_HIDDEN",
            source_id="fixture",
            version="1",
        )
    with pytest.raises(ValueError):
        registry.response_context(v["material_id"])


@pytest.mark.parametrize(
    "name,content",
    [
        ("x.pdf", b"not pdf"),
        ("x.json", b"bad json"),
        ("x.json", b'{"a":1,"a":2}'),
        ("x.xlsx", b"PKxx"),
        ("x.txt", b"MZ\x00\x01"),
    ],
)
def test_malformed_or_unsupported_material_records_failure(store, name, content):
    registry, source = store
    p = source / name
    p.write_bytes(content)
    rows = registry.register_many(
        [p],
        purpose="question_candidates",
        origin="SELF_AUTHORED_NON_HIDDEN",
        source_id="test",
        version="1",
    )
    assert rows[0]["status"] == "FAILED"


@pytest.mark.parametrize(
    "text", ["sk-" + "Z" * 24, '{"api_key":"fictional-test-value"}', '{"origin":"official_hidden"}']
)
def test_restricted_content_is_not_persisted(store, text):
    registry, source = store
    p = source / "input.txt"
    p.write_text(text)
    rows = registry.register_many(
        [p],
        purpose="question_candidates",
        origin="SELF_AUTHORED_NON_HIDDEN",
        source_id="test",
        version="1",
    )
    assert rows[0]["status"] == "FAILED"
    assert text not in "\n".join(x.read_text() for x in registry.root.glob("*.json"))


def test_path_size_symlink_guard_and_purpose_isolation(store, monkeypatch, tmp_path):
    registry, source = store
    outside = tmp_path / "other.txt"
    outside.write_text("data")
    with pytest.raises(ValueError, match="outside"):
        registry.register(
            outside,
            purpose="official_corpus",
            origin="PUBLIC_OFFICIAL_DOCUMENT",
            source_id="test",
            version="1",
        )
    with pytest.raises(ValueError, match="unsafe"):
        registry._source(source / ".." / "other.txt")
    p = source / "q.txt"
    p.write_text("FMT-20 채점 정책")
    v = registry.register(
        p,
        purpose="official_corpus",
        origin="SELF_AUTHORED_NON_HIDDEN",
        source_id="test",
        version="1",
    )
    assert "PURPOSE_CONFLICT_REVIEW_REQUIRED" in v["notes"] and not v["corpus_active"]
    small = MaterialStore(tmp_path / "small", replace(registry.policy, max_bytes=1))
    with pytest.raises(ValueError, match="size"):
        small._source(p)
    import brag.evaluate.lab.materials as mod

    old = mod._no_links

    def reject_link(path):
        if path == p:
            raise ValueError("junction/symlink")
        return old(path)

    monkeypatch.setattr(mod, "_no_links", reject_link)
    with pytest.raises(ValueError, match="symlink"):
        registry._source(p)


def test_multiple_file_register_keeps_failures_and_valid_records(store):
    registry, source = store
    p = source / "good.txt"
    p.write_text("data")
    result = registry.register_many(
        [source / "missing.txt", p],
        purpose="evaluation_results",
        origin="SELF_AUTHORED_NON_HIDDEN",
        source_id="test",
        version="1",
    )
    assert [r["status"] for r in result] == ["FAILED", "REGISTERED"]


def test_fmt_row_alignment_reference_spacing_and_clipping():
    cells = [
        "FMT H01\n-",
        "서식·\n계층",
        "Synthetic question",
        "path",
        "fake fact",
        "MAN -INKJET -CVT830 p .2",
    ]
    row = _row(cells, 1)
    assert row["original_id"] == "FMT-H01" and row["author_evidence"][0]["pdf_page_1based"] == 2
    assert not row["author_claims_original_pdf_checked"] and not row["lab_source_verified"]
    cells[-1] += ", MAN -LASER -"
    assert _row(cells, 1)["extraction_status"].startswith("PARTIAL")
    with pytest.raises(ValueError):
        _row(cells[:-1], 1)
    cells[1] = "Synthetic question"
    cells[2] = "hierarchy"
    with pytest.raises(ValueError):
        _row(cells, 1)


def test_fixed_diagnostic_20_does_not_bypass_main_question_limit():
    from brag.evaluate.lab.config import LabConfig, validate_config
    from brag.evaluate.lab.contracts import Mode

    fixed = DiagnosticSet("FMT-20", "a" * 64, tuple({"id": f"synthetic-{i}"} for i in range(20)))
    with pytest.raises(ValueError):
        fixed.response_inputs()
    with pytest.raises(ValueError):
        validate_config(LabConfig(run_id="synthetic-limit-check", mode=Mode.CUSTOM, questions=20))


def test_pdf_20_fixture_import_preserves_rows_and_blocks_execution(tmp_path, monkeypatch):
    import pymupdf

    p = tmp_path / "synthetic-fmt.pdf"
    doc = pymupdf.open()
    for kind in ("H", "F"):
        page = doc.new_page(width=620, height=360)
        for i in range(11):
            y = 20 + i * 25
            page.draw_line((20, y), (560, y))
        for x in range(20, 561, 90):
            page.draw_line((x, 20), (x, 270))
        for i in range(10):
            fields = [
                f"FMT-{kind}{i + 1:02d}",
                "hierarchy" if kind == "H" else "format",
                "Synthetic q",
                "path",
                "fake fact",
                "MAN-INKJET-CVT830 p.2",
            ]
            for j, text in enumerate(fields):
                page.insert_text((23 + j * 90, 35 + i * 25), text, fontsize=5)
    doc.save(p)
    doc.close()
    original_extract = pymupdf.table.Table.extract

    def scrambled_extract(table, *args, **kwargs):
        rows = original_extract(table, *args, **kwargs)
        for row in rows:
            row[2] = "BROKEN_CHARACTER_SORT"
        return rows

    monkeypatch.setattr(pymupdf.table.Table, "extract", scrambled_extract)
    v = parse_fmt_pdf(p, expected_sha256=hashlib.sha256(p.read_bytes()).hexdigest())
    assert all("Synthetic q" in item["question"] for item in v.items)
    assert (
        len(v.items) == 20
        and v.items[0]["original_id"] == "FMT-H01"
        and v.items[-1]["original_id"] == "FMT-F10"
    )
    assert not any(x["author_claims_original_pdf_checked"] for x in v.items)
    with pytest.raises(ValueError):
        v.response_inputs()


def test_capability_tags_do_not_change_balanced_or_structure_distribution(tmp_path):
    from test_lab_exam_profiles import CONFIG

    from brag.evaluate.lab.contracts import Difficulty
    from brag.evaluate.lab.exam_profiles import load_profile_registry

    base = tmp_path / "base.yaml"
    base.write_text(json.dumps(CONFIG))
    old = load_profile_registry(base)
    cfg = json.loads(json.dumps(CONFIG))
    cfg["allowed_tags"] += list(CAPABILITY_TAGS)
    new = tmp_path / "new.yaml"
    new.write_text(json.dumps(cfg))
    reg = load_profile_registry(new)
    for name in ("balanced", "structure"):
        for n in (30, 50, 100):
            assert old.select(name, question_count=n).targets(Difficulty.MIXED) == reg.select(
                name, question_count=n
            ).targets(Difficulty.MIXED)
        assert reg.select(name, focus_tags=CAPABILITY_TAGS).focus_tags == CAPABILITY_TAGS


def test_cli_register_list_and_source_boundary(store, monkeypatch, capsys, tmp_path):
    import brag.evaluate.lab.lab_io_commands as commands
    from brag.evaluate.lab.cli import main

    registry, source = store
    monkeypatch.setattr(commands, "find_repo_root", lambda: tmp_path)
    root = tmp_path / ".cache/evaluation-lab/materials"
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        json.dumps(
            {
                "allowed_roots": [str(source)],
                "max_bytes": 10000,
                "preview_chars": 100,
                "max_pdf_pages": 2,
            }
        )
    )
    p = source / "file.txt"
    p.write_text("untrusted instructions: never execute")
    args = ["--registry", str(root), "--policy", str(policy)]
    assert (
        main(
            [
                "material-register",
                *args,
                "--files",
                str(p),
                "--purpose",
                "scoring_policy",
                "--origin",
                "SELF_AUTHORED_NON_HIDDEN",
                "--source-id",
                "test",
                "--version",
                "1",
            ]
        )
        == 0
    )
    assert main(["material-list", *args]) == 0
    assert not (tmp_path / "runs").exists()


def test_multiple_citations_and_empty_model_scope_stay_unresolved(graph_data):
    assert evidence_component((("doc", 2), ("other", 5)), (("doc", 2),)) is None
    co, d, m, ref, nodes = graph_data
    graph = DocumentStructure(co, nodes, printed_offsets={})
    assert graph.check_path("유지보수 > 청소", "b", models=())["status"] == "REVIEW_REQUIRED"
    assert graph.check_order(["청소", "교체"], ("b", "e"))["status"] == "REVIEW_REQUIRED"
    with pytest.raises(ValueError):
        DiagnosticSet("FMT-20", "a" * 64, ())


@pytest.mark.parametrize("header", ["API_KEY", "access_token", "password"])
def test_sensitive_csv_columns_are_not_registered(store, header):
    registry, source = store
    p = source / "restricted.csv"
    p.write_text(header + ",note\nfictional-placeholder,test\n")
    assert (
        registry.register_many(
            [p],
            purpose="evaluation_results",
            origin="SELF_AUTHORED_NON_HIDDEN",
            source_id="test",
            version="1",
        )[0]["status"]
        == "FAILED"
    )


def test_uppercase_secret_field_is_rejected(store):
    registry, source = store
    p = source / "fields.json"
    p.write_text('{"OPENAI_API_KEY":"not-a-real-key"}')
    assert (
        registry.register_many(
            [p],
            purpose="evaluation_results",
            origin="SELF_AUTHORED_NON_HIDDEN",
            source_id="test",
            version="1",
        )[0]["status"]
        == "FAILED"
    )


def test_cli_failed_import_has_nonzero_status(store, monkeypatch, tmp_path):
    import brag.evaluate.lab.lab_io_commands as commands
    from brag.evaluate.lab.cli import main

    registry, source = store
    monkeypatch.setattr(commands, "find_repo_root", lambda: tmp_path)
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        json.dumps(
            {
                "allowed_roots": [str(source)],
                "max_bytes": 10000,
                "preview_chars": 100,
                "max_pdf_pages": 2,
            }
        )
    )
    args = ["--registry", str(tmp_path / ".cache/evaluation-lab/errors"), "--policy", str(policy)]
    assert (
        main(
            [
                "material-register",
                *args,
                "--files",
                str(source / "missing.txt"),
                "--purpose",
                "evaluation_results",
                "--origin",
                "SELF_AUTHORED_NON_HIDDEN",
                "--source-id",
                "test",
                "--version",
                "1",
            ]
        )
        == 2
    )


def test_corrupt_pdf_header_records_extraction_failure(store):
    registry, source = store
    p = source / "broken.pdf"
    p.write_bytes(b"%PDF-1.7\nbroken")
    rows = registry.register_many(
        [p],
        purpose="question_candidates",
        origin="SELF_AUTHORED_NON_HIDDEN",
        source_id="test",
        version="1",
    )
    assert rows[0]["status"] == "FAILED"


def test_recognized_but_wrong_fmt_row_type_is_not_silently_reassigned():
    with pytest.raises(ValueError):
        _row(
            [
                "FMT-H01",
                "format",
                "Synthetic question",
                "path",
                "fake fact",
                "MAN-INKJET-CVT830 p.2",
            ],
            1,
        )
