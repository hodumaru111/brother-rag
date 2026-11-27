"""호환 껍데기 — 구현은 `brag.retrieve.relation` 으로 옮겼다(운영 경로, src/ 안).

기존 설정(`retrieval.factory: exp_day5.relation_retrieval:build_retriever`)과 기존 import 는 그대로 동작한다.
새 설정은 `brag.retrieve.relation:build_retriever` 를 쓴다. 두 경로는 같은 함수다(이전 전후 동치 시험: tests/test_relation_move.py).
"""

from brag.retrieve.relation import *  # noqa: F401,F403
from brag.retrieve.relation import (  # noqa: F401
    LEXICON,
    MODE_WORDS,
    NEGATED_MANUAL,
    PROCEDURE,
    QSG_CUE,
    SOURCE_BROCHURE,
    SOURCE_MANUAL,
    SOURCE_WORDS,
    RelationalRetriever,
    RelationIndex,
    build_retriever,
    compact,
)
