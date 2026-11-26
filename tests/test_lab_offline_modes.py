"""No-cost / retrieval-only modes: guards, parsing, cache coverage, chunk quality. No API calls, no key needed."""

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "competition_mvp" / "ui"))
import offline_modes as O  # noqa: E402


def exam(items):
    return {"items": [{"item": i} for i in items]}


def item(qid, answerable=True, models=("DCP-T830DW",), pages=(("MAN-INKJET-CVT830", 459),), q=None):
    return {
        "qid": qid,
        "question": q or f"질문 {qid}",
        "category": "spec" if answerable else "no_evidence",
        "target_models": list(models) if answerable else [],
        "answerable": answerable,
        "gold_answer": "x",
        "key_facts": ["x"] if answerable else [],
        "gold_evidence": [{"document_id": d, "page": p} for d, p in pages] if answerable else [],
        "source": "team",
        "author": "t",
    }


def test_offline_environment_cannot_reach_the_network_or_use_a_real_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-looking")
    env = O.tune_env("/tmp/wt", allow_api=False)
    assert env["OPENAI_API_KEY"] == "offline-no-calls" and "sk-real" not in json.dumps(env)
    assert env["HTTPS_PROXY"].endswith(":9") and env["HF_HUB_OFFLINE"] == "1"
    assert O.tune_env("/tmp/wt", allow_api=True, api_key="K")["OPENAI_API_KEY"] == "K"


def test_no_evidence_questions_are_excluded_from_retrieval_denominator():
    e = exam([item("a"), item("b", answerable=False)])
    assert O.split_counts(e) == {"total": 2, "answerable": 1, "no_evidence": 1}


def test_eval_export_uses_corpus_document_ids(tmp_path):
    out = O.export_eval_jsonl(exam([item("a")]), tmp_path / "e.jsonl")
    d = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    assert d["gold_evidence"] == [{"document_id": "inkjet_ko", "page": 459}]


def test_cache_coverage_counts_only_stored_question_vectors(tmp_path):
    e = exam([item("a", q="Q1"), item("b", q="Q2")])
    assert O.cache_coverage(tmp_path, e) == (0, 2)
    cdir = tmp_path / "runs" / "cache"
    cdir.mkdir(parents=True)
    (cdir / "query_embeddings_text-embedding-3-small.json").write_text(
        json.dumps({hashlib.sha256(b"Q1").hexdigest(): [0.1]}), encoding="utf-8"
    )
    assert O.cache_coverage(tmp_path, e) == (1, 2)


def test_parse_table_of_the_existing_tool_output():
    out = "정답형 2문항\n| 구성 | Hit@1 | Hit@5 | coverage@5 |\n|---|---:|---:|---:|\n| vector | 1/2 | 2/2 | 0.750 |\n"
    assert O.parse_table(out) == [
        {"구성": "vector", "Hit@1": "1/2", "Hit@5": "2/2", "coverage@5": "0.750"}
    ]


def test_chunk_quality_flags_missing_pages_and_untagged_models(tmp_path):
    chunks = [
        {
            "document_id": "inkjet_ko",
            "page_start": 459,
            "page_end": 459,
            "applicable_models": ["DCP-T730DW"],
            "chunk_type": "table_row",
        }
    ]
    p = tmp_path / "c.jsonl"
    p.write_text("\n".join(json.dumps(c) for c in chunks), encoding="utf-8")
    e = exam([item("a", models=("DCP-T830DW",)), item("b", pages=(("MAN-INKJET-CVT830", 1),))])
    r = O.chunk_quality(p, e)
    by = {x["qid"]: x for x in r["rows"]}
    assert by["a"]["대상 모델 태그 누락"] == ["DCP-T830DW"] and by["b"][
        "근거 페이지에 청크 없음"
    ] == ["MAN-INKJET-CVT830 p1"]
    assert (
        r["api_calls"] == {"llm": 0, "embedding": 0}
        and r["pass"] == 0
        and "검색 성능" in r["not_measured"]
    )
