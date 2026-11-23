"""Synthetic inputs only. No official PDF or chunk text is embedded."""

import hashlib
import json
import shutil
import subprocess

import pytest

pymupdf = pytest.importorskip("pymupdf")

from brag.ingest import quality  # noqa: E402
from brag.schemas import Chunk  # noqa: E402


@pytest.fixture
def policy():
    return quality.Policy(20, 80, 4, True)


def chunk(text, **changes):
    values = dict(
        chunk_id="test:p0001:0001",
        document_id="test",
        document_type="laser_manual",
        applicable_models=["HL-L2464DW"],
        model_tag_source="document",
        title="Synthetic",
        page_start=1,
        page_end=1,
        source_url="https://example.com/synthetic",
        version="test",
        collected_at="2026-11-22T00:00:00Z",
        text=text,
    )
    return Chunk.model_validate(values | changes)


@pytest.fixture
def inputs(tmp_path):
    raw = tmp_path / "raw"
    raw.mkdir()
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "Synthetic power rating 25 W and width 50 mm.")
    pdf.save(raw / "test.pdf")
    pdf.close()
    item = chunk("Synthetic power rating 25 W and width 50 mm.")
    chunks = tmp_path / "source.jsonl"
    chunks.write_text(item.model_dump_json() + "\n", encoding="utf-8")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "document_id": "test",
                        "file_name": "test.pdf",
                        "pages": 1,
                        "sha256": quality.sha256(raw / "test.pdf"),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return chunks, manifest, raw


@pytest.mark.parametrize(
    "text,kind",
    [
        ("한글 \ufffd 문자", "replacement_character"),
        ("25\x02 W", "control_character"),
        ("한글\u200c설명", "unusual_unicode"),
        ("HL-L24\ufffd64DW", "model_interrupted"),
        ("\u3400\u3401\u3402\u3403", "unusual_script_cluster"),
        ("\u1100\u1161 합성", "hangul_jamo_sequence"),
    ],
)
def test_candidates_stay_suspected(text, kind, policy):
    findings = quality.inspect_text(chunk(text), policy)
    assert kind in {f.problem_type for f in findings}
    assert all(f.status == "SUSPECTED" for f in findings)


@pytest.mark.parametrize(
    "text",
    [
        "정상 한글과 한자 漢字, © ® ™ ± × μ Ω ² ℃",
        "Brother HL-L2464DW, IEEE 802.11, WPA2-PSK(AES)",
        "5 W\n12 mm\t80 g/m²",
        "설명 ㄱ 하나, 질문?",
    ],
)
def test_normal_text_is_not_flagged(text, policy):
    assert quality.inspect_text(chunk(text), policy) == []


def test_quantity_comparison_ignores_whitespace(policy):
    item = chunk("4 . 1 \n W, 50\nmm, 80 g / m²")
    assert quality.compare_quantities(item, "4.1W, 50 mm, 80g/m²", policy, True) == []


def test_digit_loss_and_unit_change_are_candidates(policy):
    out = quality.compare_quantities(chunk("2 W, 50 cm"), "25 W, 50 mm", policy, True)
    assert {f.problem_type for f in out} == {
        "quantity_not_in_pdf_text",
        "pdf_quantity_missing_from_chunk",
    }
    assert all(f.status == "SUSPECTED" for f in out)


def test_partial_chunk_does_not_claim_pdf_omission(policy):
    assert quality.compare_quantities(chunk("25 W"), "25 W and 50 mm", policy, False) == []


def test_omission_check_can_be_disabled(policy):
    values = quality.asdict(policy) | {"compare_page_omissions": False}
    assert (
        quality.compare_quantities(chunk("25 W"), "25 W and 50 mm", quality.Policy(**values), True)
        == []
    )


def test_audit_inputs_unchanged(inputs, policy):
    chunks, manifest, raw = inputs
    before = {p: quality.sha256(p) for p in (chunks, manifest, raw / "test.pdf")}
    report = quality.audit(chunks, manifest, raw, policy)
    assert report["chunk_count"] == 1
    assert report["findings"] == []
    assert before == {p: quality.sha256(p) for p in before}


def test_missing_pdf_is_unverified(inputs, policy):
    chunks, manifest, raw = inputs
    (raw / "test.pdf").unlink()
    report = quality.audit(chunks, manifest, raw, policy)
    assert report["summary"]["by_status"] == {"UNVERIFIED": 1}


def test_mismatched_pdf_hash_is_not_compared(inputs, policy):
    chunks, manifest, raw = inputs
    doc = json.loads(manifest.read_text())
    doc["documents"][0]["sha256"] = "0" * 64
    manifest.write_text(json.dumps(doc))
    report = quality.audit(chunks, manifest, raw, policy)
    assert report["findings"][0]["problem_type"] == "source_unavailable"


def test_sparse_source_is_unverified_not_corrupt(inputs, policy):
    chunks, manifest, raw = inputs
    high = quality.Policy(1000, policy.evidence_characters, 4, True)
    out = quality.audit(chunks, manifest, raw, high)
    assert any(
        f["problem_type"] == "low_source_text" and f["status"] == "UNVERIFIED"
        for f in out["findings"]
    )


def test_human_confirmation_requires_matching_hashes(tmp_path):
    report = {"input_hashes": {"source": "abc"}, "findings": [{"finding_id": "f"}]}
    path = tmp_path / "reviews.json"
    path.write_text(
        json.dumps(
            {
                "input_hashes": {"source": "abc"},
                "reviews": [
                    {
                        "finding_id": "f",
                        "status": "CONFIRMED",
                        "reviewer": "Human",
                        "note": "Compared with rendered synthetic page.",
                    }
                ],
            }
        )
    )
    quality.apply_reviews(report, path)
    assert report["findings"][0]["status"] == "CONFIRMED"
    report["input_hashes"]["source"] = "changed"
    with pytest.raises(ValueError, match="hashes"):
        quality.apply_reviews(report, path)


@pytest.mark.parametrize(
    "change",
    [
        {"finding_id": "unknown"},
        {"reviewer": ""},
        {"note": ""},
        {"status": "ERROR"},
    ],
)
def test_review_cannot_silently_confirm(tmp_path, change):
    report = {"input_hashes": {}, "findings": [{"finding_id": "f"}]}
    review = dict(finding_id="f", status="CONFIRMED", reviewer="Human", note="Source checked")
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps({"input_hashes": {}, "reviews": [review | change]}))
    with pytest.raises(ValueError):
        quality.apply_reviews(report, path)


def test_cli_json_csv_and_no_overwrite(inputs, policy, tmp_path, capsys, cli_config):
    chunks, manifest, raw = inputs
    cfg = tmp_path / "rules.yaml"
    cfg.write_text(
        "text_quality:\n  min_page_characters: 20\n  evidence_characters: 80\n"
        "  unusual_script_min_characters: 4\n  compare_page_omissions: true\n"
    )
    args = [
        "--chunks",
        str(chunks),
        "--manifest",
        str(manifest),
        "--raw-dir",
        str(raw),
        "--config",
        str(cfg),
    ]
    output = tmp_path / "runs/report.json"
    assert quality.main(args + ["--output", str(output)]) == 0
    assert json.loads(output.read_text())["chunk_count"] == 1
    previous = output.read_bytes()
    with pytest.raises(SystemExit) as error:
        quality.main(args + ["--output", str(output)])
    assert error.value.code == 2 and output.read_bytes() == previous
    csv_path = tmp_path / "runs/report.csv"
    assert quality.main(args + ["--output", str(csv_path), "--format", "csv"]) == 0
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf")
    assert "finding_id,status,chunk_id" in csv_path.read_text(encoding="utf-8-sig")
    assert quality.sha256(chunks) == hashlib.sha256(chunks.read_bytes()).hexdigest()


def test_cli_refuses_input_as_output(inputs, tmp_path, cli_config, capsys):
    chunks, manifest, raw = inputs
    with pytest.raises(SystemExit):
        quality.main(
            [
                "--chunks",
                str(chunks),
                "--manifest",
                str(manifest),
                "--raw-dir",
                str(raw),
                "--config",
                str(cli_config),
                "--output",
                str(chunks),
            ]
        )

    assert "Output already exists" in capsys.readouterr().err


def test_policy_must_come_from_yaml():
    with pytest.raises(KeyError):
        quality.Policy.from_config({})
    with pytest.raises(ValueError):
        quality.Policy.from_config(
            {
                "text_quality": {
                    "min_page_characters": True,
                    "evidence_characters": 80,
                    "unusual_script_min_characters": 4,
                    "compare_page_omissions": True,
                }
            }
        )


def test_manifest_cannot_escape_raw_directory(inputs, policy):
    chunks, manifest, raw = inputs
    value = json.loads(manifest.read_text())
    value["documents"][0]["file_name"] = "../outside.pdf"
    manifest.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="escapes"):
        quality.audit(chunks, manifest, raw, policy)


@pytest.fixture
def cli_config(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text("runs/\n", encoding="utf-8")
    monkeypatch.setattr(quality, "repository_root", lambda: tmp_path)
    cfg = tmp_path / "rules.yaml"
    cfg.write_text(
        "text_quality:\n  min_page_characters: 20\n  evidence_characters: 80\n"
        "  unusual_script_min_characters: 4\n  compare_page_omissions: true\n",
        encoding="utf-8",
    )
    return cfg


def test_missing_quantities_have_unique_repeatable_private_ids(policy):
    first = quality.compare_quantities(chunk("Synthetic text"), "25 W 50 mm 80 kg", policy, True)
    again = quality.compare_quantities(chunk("Synthetic text"), "25 W 50 mm 80 kg", policy, True)
    assert len(first) == len({f.finding_id for f in first}) == 3
    assert [f.finding_id for f in first] == [f.finding_id for f in again]
    assert all(len(f.finding_id) == 64 and "25 W" not in f.finding_id for f in first)


def test_repeated_identical_excerpts_use_character_offsets(policy):
    findings = quality.inspect_text(chunk("\ufffd" * 85), policy)
    assert len(findings) == len({f.finding_id for f in findings}) == 85
    assert [f.finding_id for f in findings] == [
        f.finding_id for f in quality.inspect_text(chunk("\ufffd" * 85), policy)
    ]


def test_omission_reviews_stay_independent(tmp_path, policy):
    findings = quality.compare_quantities(chunk("Synthetic"), "25 W 50 mm 80 kg", policy, True)
    report = {"input_hashes": {}, "findings": [quality.asdict(f) for f in findings]}
    review = dict(
        finding_id=findings[0].finding_id,
        status="CONFIRMED",
        reviewer="Synthetic reviewer",
        note="Synthetic source checked",
    )
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps(dict(input_hashes={}, reviews=[review])))
    quality.apply_reviews(report, path)
    assert [f["status"] for f in report["findings"]] == ["CONFIRMED", "SUSPECTED", "SUSPECTED"]


def test_duplicate_report_ids_are_rejected_before_applying(tmp_path):
    report = {
        "input_hashes": {},
        "findings": [
            {"finding_id": "duplicate", "status": "SUSPECTED"},
            {"finding_id": "duplicate", "status": "SUSPECTED"},
        ],
    }
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps(dict(input_hashes={}, reviews=[])))
    with pytest.raises(ValueError, match="Duplicate finding_id"):
        quality.apply_reviews(report, path)
    assert all(f["status"] == "SUSPECTED" for f in report["findings"])


def test_invalid_later_review_does_not_partially_apply(tmp_path):
    report = {"input_hashes": {}, "findings": [{"finding_id": "f", "status": "SUSPECTED"}]}
    review = dict(finding_id="f", status="CONFIRMED", reviewer="Synthetic", note="Checked")
    path = tmp_path / "reviews.json"
    path.write_text(
        json.dumps(dict(input_hashes={}, reviews=[review, review | {"finding_id": "unknown"}]))
    )
    with pytest.raises(ValueError):
        quality.apply_reviews(report, path)
    assert report["findings"][0]["status"] == "SUSPECTED"


def test_hash_roles_and_review_portability_after_relocation(inputs, policy, tmp_path):
    chunks, manifest, raw = inputs
    chunks.write_text(chunk("Synthetic \ufffd").model_dump_json() + "\n", encoding="utf-8")
    first = quality.audit(chunks, manifest, raw, policy)
    assert set(first["input_hashes"]) == {"chunks", "manifest", "pdf:test"}
    assert first["input_hashes"] == {
        "chunks": quality.sha256(chunks),
        "manifest": quality.sha256(manifest),
        "pdf:test": quality.sha256(raw / "test.pdf"),
    }
    target = tmp_path / "different-PC"
    target.mkdir()
    shutil.copyfile(chunks, target / "renamed.jsonl")
    shutil.copyfile(manifest, target / "renamed-manifest.json")
    shutil.copytree(raw, target / "different-raw")
    second = quality.audit(
        target / "renamed.jsonl", target / "renamed-manifest.json", target / "different-raw", policy
    )
    assert first == second
    serialized = json.dumps(second, ensure_ascii=False)
    assert str(tmp_path) not in serialized and "different-PC" not in serialized
    review = dict(
        finding_id=first["findings"][0]["finding_id"],
        status="CONFIRMED",
        reviewer="Synthetic reviewer",
        note="Synthetic source comparison",
    )
    path = tmp_path / "reviews.json"
    path.write_text(
        json.dumps(
            dict(
                input_hashes=first["input_hashes"],
                policy_sha256=first["policy_sha256"],
                reviews=[review],
            )
        )
    )
    quality.apply_reviews(second, path)
    assert second["findings"][0]["status"] == "CONFIRMED"


def test_review_policy_hash_conflict_is_rejected(tmp_path):
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps(dict(input_hashes={}, policy_sha256="different", reviews=[])))
    with pytest.raises(ValueError, match="policy"):
        quality.apply_reviews(
            {"input_hashes": {}, "policy_sha256": "current", "findings": []}, path
        )


def test_old_absolute_path_review_hashes_fail_explicitly(tmp_path):
    path = tmp_path / "reviews.json"
    path.write_text(json.dumps(dict(input_hashes={"/old/pc/source.jsonl": "same"}, reviews=[])))
    with pytest.raises(ValueError, match="hashes"):
        quality.apply_reviews({"input_hashes": {"chunks": "same"}, "findings": []}, path)


def test_duplicate_ids_rejected_without_reviews(inputs, policy, monkeypatch):
    f = quality.finding(chunk("Synthetic"), 1, "synthetic", "", "Review")
    monkeypatch.setattr(quality, "inspect_text", lambda *_: [f, f])
    with pytest.raises(ValueError, match="Duplicate finding_id"):
        quality.audit(*inputs, policy)


def test_sparse_pages_count_distinct_from_chunks(inputs, policy):
    chunks, manifest, raw = inputs
    rows = [chunk("Synthetic", chunk_id=f"test:p0001:{i:04}") for i in (1, 2)]
    chunks.write_text("".join(c.model_dump_json() + "\n" for c in rows), encoding="utf-8")
    high = quality.Policy(1000, 80, 4, False)
    report = quality.audit(chunks, manifest, raw, high)
    assert report["summary"]["by_type"]["low_source_text"] == 2
    assert report["summary"]["pages_by_type"]["low_source_text"] == 1


def test_quantity_context_is_near_candidate_not_page_start(policy):
    source = "Unrelated introduction. " * 20 + "Synthetic local rating 25 W and end."
    findings = quality.compare_quantities(
        chunk("Synthetic local rating 2 W"), source, policy, False
    )
    assert findings[0].source_evidence
    assert "25 W" in findings[0].source_evidence
    assert not findings[0].source_evidence.startswith("Unrelated introduction.")


@pytest.mark.parametrize("target", ["docs/report.json", "outside/report.json", "raw/report.json"])
def test_cli_requires_git_ignored_output(inputs, cli_config, tmp_path, target, capsys):
    chunks, manifest, raw = inputs
    with pytest.raises(SystemExit) as error:
        quality.main(
            [
                "--chunks",
                str(chunks),
                "--manifest",
                str(manifest),
                "--raw-dir",
                str(raw),
                "--config",
                str(cli_config),
                "--output",
                str(tmp_path / target),
            ]
        )
    assert error.value.code == 2
    assert "Git-ignored" in capsys.readouterr().err
    assert not (tmp_path / target).exists()


def test_ignored_looking_folder_outside_repository_is_rejected(inputs, cli_config, tmp_path):
    with pytest.raises(ValueError, match="inside this worktree"):
        quality.safe_output(tmp_path.parent / "runs/report.json", inputs[2])


def test_tracked_report_path_is_not_allowed(inputs, cli_config, tmp_path):
    output = tmp_path / "runs/tracked.json"
    output.parent.mkdir()
    output.write_text("Synthetic previous file")
    subprocess.run(
        ["git", "-C", str(tmp_path), "add", "-f", "runs/tracked.json"],
        check=True,
        capture_output=True,
    )
    output.unlink()
    with pytest.raises(ValueError, match="Git-ignored"):
        quality.safe_output(output, inputs[2])
