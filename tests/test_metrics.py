from datetime import datetime

from brag.evaluate.metrics import compute_metrics
from brag.schemas import EvalItem, Grade, LLMCall, RetrievalHit, RunRecord

ITEMS = [
    EvalItem(
        qid="q1",
        question="",
        category="spec",
        target_models=["HL-L2464DW"],
        answerable=True,
        key_facts=["a"],
        source="team",
        gold_evidence=[{"document_id": "laser_ko", "page": 10}],
    ),
    EvalItem(
        qid="q2",
        question="",
        category="howto",
        target_models=["HL-L2464DW"],
        answerable=True,
        key_facts=["a"],
        source="team",
        gold_evidence=[{"document_id": "laser_ko", "page": 50}],
    ),
    EvalItem(qid="q3", question="", category="no_evidence", answerable=False, source="team"),
]


def rec(qid, status, hits=(), lat=1000.0, calls=()):
    return RunRecord(
        run_id="r",
        qid=qid,
        config_name="c",
        git_sha="x",
        started_at=datetime.now(),
        latency_ms=lat,
        status=status,
        retrieval={"rerank": list(hits)},
        llm_calls=list(calls),
    )


def hit(rank, page):
    return RetrievalHit(
        chunk_id=f"laser_ko:p{page:04d}:0001",
        rank=rank,
        score=1.0,
        document_id="laser_ko",
        page_start=page,
        page_end=page,
        applicable_models=["HL-L2464DW"],
    )


def test_core_metrics():
    recs = [
        rec(
            "q1",
            "answered",
            [hit(1, 10)],
            calls=[
                LLMCall(
                    model="m", purpose="generate", input_tokens=100, output_tokens=50, cost_usd=0.01
                )
            ],
        ),
        rec("q2", "insufficient_evidence", [hit(1, 99)]),  # 부당 거부 + 검색 실패
        rec("q3", "insufficient_evidence", lat=500.0),  # 올바른 거부
    ]
    grades = [Grade(run_id="r", qid="q1", answer_score=1.0, evidence_score=1.0, grader="B")]
    m = compute_metrics(ITEMS, recs, grades)
    assert m["answer_accuracy"] == round(2 / 3, 4)  # q1=1, q2=0(부당거부), q3=1
    assert m["evidence_accuracy"] == 1.0
    assert m["hit@5"] == 0.5
    assert m["abstention_accuracy"] == round(2 / 3, 4)
    assert m["false_refusal_rate"] == 0.5
    assert m["no_evidence_refusal_rate"] == 1.0
    assert m["tokens"]["total"] == 150
    assert m["cost_usd"]["per_question"] == round(0.01 / 3, 6)


def test_missing_and_timeout_count_as_failure():
    recs = [rec("q1", "timeout", lat=61000.0)]
    m = compute_metrics(ITEMS, recs, [])
    assert m["answer_accuracy"] == 0.0
    assert m["n_missing"] == 2 and m["n_timeout"] == 1
    assert m["success_rate"] == 0.0
