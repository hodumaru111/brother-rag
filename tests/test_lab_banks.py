"""Registered question banks: counts, schema, blind protection, and the additive full-bank / subset freeze options."""

import json
from pathlib import Path

import pytest

from brag.evaluate.lab import competition_exam as CE

BANKS = Path(__file__).resolve().parents[1] / "scripts" / "competition_mvp" / "banks"
CAT = json.loads((BANKS / "BANK_CATALOG.json").read_text(encoding="utf-8"))
BY_ID = {b["id"]: b for b in CAT["banks"]}


def load(bid):
    return CE.read_json(BANKS / f"{bid}.bank.json")


def test_counts_and_sources_recorded():
    assert {k: v["registered"] for k, v in BY_ID.items() if k != "ALL_APPROVED_NONBLIND"} == {
        "MIX100_V2": 100,
        "DAY4_REASONING30": 30,
        "V6_DEV112": 112,
        "V6_REASON30": 30,
        "V6_REASON30B": 30,
        "V6_MAX15": 15,
        "V6_MAX15B": 15,
    }
    assert all(s["verified_against_expected"] for s in CAT["sources"]) and len(CAT["sources"]) == 3


def test_mix100_v2_contract():
    b = load("MIX100_V2")
    rows = b["items"]
    assert len(rows) == 100
    assert sorted((r["difficulty"] for r in rows), key=str) and {
        d: sum(r["difficulty"] == d for r in rows) for d in ("하", "중", "상")
    } == {"하": 3, "중": 49, "상": 48}
    refusals = [r for r in rows if not r["item"]["answerable"]]
    assert sorted(r["item"]["qid"] for r in refusals) == [f"MIX2-{n:03d}" for n in range(91, 101)]
    assert all(r["item"]["gold_evidence"] == [] for r in refusals)
    assert all(r["item"]["gold_evidence"] for r in rows if r["item"]["answerable"])


def test_v6_difficulty_not_invented_and_blind_not_in_git():
    for bid in ("V6_DEV112", "V6_REASON30"):
        assert {r["difficulty"] for r in load(bid)["items"]} == {"미지정"}
    committed = " ".join(p.name for p in BANKS.iterdir())
    assert "REASON30B" not in committed and "MAX15" not in committed
    text = "".join(p.read_text(encoding="utf-8") for p in BANKS.glob("*.json"))
    assert "R26B-" not in text and "M26-" not in text and "M26B" not in text
    assert (
        BY_ID["V6_MAX15"]["blind"]
        and BY_ID["V6_REASON30B"]["blind"]
        and BY_ID["V6_MAX15B"]["blind"]
    )


def test_document_ids_are_normalised():
    ok = {"MAN-INKJET-CVT830", "MAN-LASER-CVL2508", "QSG-INKJET-CVT830", "QSG-LASER-CVL2480"}
    for bid in ("MIX100_V2", "DAY4_REASONING30", "V6_DEV112", "V6_REASON30"):
        for r in load(bid)["items"]:
            assert {e["document_id"] for e in r["item"]["gold_evidence"]} <= ok


def test_full_bank_and_subset_freeze_options_keep_contract():
    bank = load("MIX100_V2")
    rows, sel = CE.choose(bank, 0, full_bank=True)
    assert len(rows) == 100 and sel == {"mode": "full_bank", "requested": 100}
    rows, sel = CE.choose(bank, 0, qids=["MIX2-005", "MIX2-001"])
    assert [r["item"]["qid"] for r in rows] == ["MIX2-001", "MIX2-005"] and sel["mode"] == "subset"
    with pytest.raises(ValueError):
        CE.choose(bank, 0, qids=["NOPE"])
    with pytest.raises(
        ValueError
    ):  # old behaviour unchanged: 15 questions without a mode is still rejected
        CE.choose(bank, 15)
