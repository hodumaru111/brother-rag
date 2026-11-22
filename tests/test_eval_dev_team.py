"""팀 DEV 평가셋(eval/dev_team.jsonl) 형식 검증.

원문 PDF 없이도 CI에서 돌 수 있는 검사만 한다 (스키마, qid 유일, 정답 근거의 문서·페이지 범위, 유형 구성).
정답 문구가 실제 PDF 페이지와 맞는지는 PDF가 있는 로컬에서 A가 대조한다.
"""

import json
from pathlib import Path

from brag.schemas import Category, EvalItem

ROOT = Path(__file__).resolve().parents[1]
ITEMS = [
    EvalItem.model_validate_json(line)
    for line in (ROOT / "eval" / "dev_team.jsonl").read_text(encoding="utf-8").splitlines()
    if line.strip() and not line.lstrip().startswith("//")
]
PAGES = {
    d["document_id"]: d["pages"]
    for d in json.loads((ROOT / "data" / "manifest.json").read_text(encoding="utf-8"))["documents"]
}


def test_qids_are_unique():
    qids = [i.qid for i in ITEMS]
    assert len(qids) == len(set(qids))


def test_all_items_are_team_source():
    assert all(i.source == "team" for i in ITEMS)


def test_gold_evidence_points_to_existing_pdf_pages():
    for item in ITEMS:
        for ev in item.gold_evidence:
            assert ev.document_id in PAGES, item.qid
            assert 1 <= ev.page <= PAGES[ev.document_id], (item.qid, ev)


def test_no_evidence_items_have_no_gold_evidence():
    for item in ITEMS:
        if item.category == Category.NO_EVIDENCE:
            assert not item.gold_evidence and not item.key_facts, item.qid


def test_covers_every_category():
    assert {i.category for i in ITEMS} == set(Category)
