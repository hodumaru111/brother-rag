"""PR-TableRAG 관계 검색 옵션 (기존 검색을 대체하지 않고 위에 얹는 래퍼).

설정(config)에서 retrieval.factory 를 'exp_day5.relation_retrieval:build_retriever' 로 지정하면 켜진다. 끄면 기존 그대로.

원리 (논문 아이디어를 이 프로젝트 데이터에 맞춘 것이며 논문 방법 전체의 재현이 아니다)
- Schema-aware : 질문에서 (명시된 모델, 요구 사양 항목, 측정 모드 조건)을 읽는다. 항목 동의어는 아래 LEXICON 하나뿐이며
  브로슈어 항목명·기존 설명서 용어에서 만든다. qid·문항별 규칙은 없다.
- Cell-aware   : 관계 사실 저장소(facts.jsonl)에서 (모델 × 항목 × 모드) 셀을 직접 찾아 그 사실의 청크를 후보에 주입한다.
  질문에 모델이 둘 이상이면 같은 조건의 비교 행 청크도 주입한다.
안전장치
- 질문에 대상 모델이 없거나(임의로 모델을 좁히지 않는다), 항목이 하나도 인식되지 않으면 기존 결과를 그대로 돌려준다.
- 주입 개수는 max_inject 로 제한하고, 기존 후보는 뒤에서 밀려날 뿐 삭제하지 않는다(top_k 안에서만).
- 주입은 근거 후보의 추가일 뿐 답을 정하지 않는다. LLM 호출 없음.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from brag.schemas import RetrievalHit

# (이름, 질문 정규식, 사실 항목(attribute_normalized)에 포함될 공백 없는 문자열 후보, 구역(section) 후보)
LEXICON: list[tuple[str, str, list[str], list[str]]] = [
    (
        "print_speed",
        r"인쇄\s*속도|프린트\s*속도|출력\s*속도|\bppm\b|\bipm\b|분당",
        ["인쇄속도"],
        [],
    ),
    ("copy_speed", r"복사\s*속도|\bcpm\b", ["복사속도"], []),
    ("fpot", r"첫\s*장\s*인쇄|FPOT", ["첫장인쇄시간"], []),
    ("fcot", r"첫\s*장\s*복사|FCOT", ["복사속도"], []),
    (
        "size_weight",
        r"무게|중량|\bkg\b|제품\s*크기|치수|크기\s*\(",
        ["제품크기", "무게", "크기"],
        ["크기및무게", "크기[WXDXH(무게)]"],
    ),
    ("memory", r"메모리", ["메모리"], []),
    ("display", r"디스플레이|\bLCD\b|액정", ["디스플레이"], []),
    ("adf", r"\bADF\b|자동\s*문서\s*(?:급지대|공급)", ["자동문서급지대"], []),
    (
        "tray",
        r"용지함|급지대|다목적|수동\s*급지|출력\s*용지",
        ["용지함용량", "표준용지함", "수동급지대", "출력용지함"],
        [],
    ),
    ("paper_size", r"용지\s*크기|사용\s*가능\s*용지", ["사용가능용지크기"], []),
    ("duplex", r"양면", ["양면인쇄"], []),
    (
        "function",
        r"팩스\s*기능|스캔\s*기능|복사\s*기능|기능이\s*(?:있|없)|지원하는\s*기능|주요\s*기능",
        ["기능", "주요기능"],
        [],
    ),
    (
        "fax",
        r"팩스|모뎀|다이얼|브로드캐스팅|PC\s*팩스",
        [
            "모뎀속도",
            "최대팩스크기",
            "스피드다이얼",
            "그룹다이얼",
            "브로드캐스팅",
            "PC팩스",
            "메모리전송",
        ],
        ["팩스기능"],
    ),
    (
        "scan",
        r"스캔\s*(?:속도|해상도|크기)|스캐너",
        ["스캔속도", "스캔해상도", "최대스캔크기", "스캐너"],
        [],
    ),
    ("interface", r"인터페이스|이더넷|USB|Wi-?Fi|무선\s*랜|무선랜", ["인터페이스"], []),
    ("mobile", r"모바일|AirPrint|Mopria", ["모바일솔루션"], []),
    ("cloud", r"클라우드|WebConnect|웹\s*커넥트", ["Brother클라우드앱", "WebConnect"], []),
    (
        "ink_toner",
        r"잉크|토너|드럼|소모품|수명",
        ["잉크", "표준토너", "대용량토너", "드럼"],
        ["소모품"],
    ),
    ("noise_power", r"소음|전력\s*소비|소비\s*전력|\bdB\b", ["소음수준", "전력소비량"], []),
    ("resolution", r"해상도|\bdpi\b", ["인쇄해상도", "복사해상도", "스캔해상도", "해상도"], []),
    ("os", r"운영\s*체제|\bOS\b|Windows|macOS", ["지원되는운영체제", "지원운영체제"], []),
]
MODE_WORDS = {
    "ESAT": "ESAT",
    "sESAT": "sESAT",
    "에코": "에코 모드",
    "FPOT": "FPOT",
    "FCOT": "FCOT",
    "대기": "대기 모드",
}


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


class RelationIndex:
    def __init__(self, facts_path: Path, chunks_by_id: dict):
        self.facts = [
            json.loads(ln)
            for ln in facts_path.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        self.chunks = chunks_by_id
        self.by_model: dict[str, list[dict]] = {}
        for f in self.facts:
            self.by_model.setdefault(f["model"], []).append(f)

    def parse(self, query: str) -> tuple[list[str], list[str]]:
        attrs = [name for name, rx, *_ in LEXICON if re.search(rx, query, re.IGNORECASE)]
        modes = [v for k, v in MODE_WORDS.items() if k in query]
        return attrs, modes

    def _score(self, f: dict, attr: str, modes: list[str]) -> int:
        """사실 f 가 질문 항목 attr(+모드 조건)에 얼마나 맞는지. 0 이면 무관."""
        labels, secs = next((lb, sc) for n, _, lb, sc in LEXICON if n == attr)
        lab, sec = f["attribute_normalized"], compact(f["section"] or "")
        exact = lab in labels
        part = any(x == lab or (len(x) >= 4 and x in lab) for x in labels)
        score = (2 if exact else 1) if (exact or part or sec in secs) else 0
        if not score:
            return 0
        if modes:  # 모드 조건이 질문에 있으면 모드가 있는 항목은 일치할 때만
            if f["measurement_mode"] and not set(f["measurement_mode"]) & set(modes):
                return 0
            if set(f["measurement_mode"]) & set(modes):
                score += 2
        return score

    def cells(self, query: str, models: list[str]) -> dict[tuple[str, str], list[str]]:
        """질문이 요구하는 칸 {(모델, 항목): [그 칸을 담은 사실·비교 행 청크 ID]}. 모델·항목이 불확실하면 빈 dict."""
        models = [m for m in dict.fromkeys(models) if m in self.by_model]
        attrs, modes = self.parse(query)
        out: dict[tuple[str, str], list[str]] = {}
        for m in models:
            for f in self.by_model[m]:
                if not f["table_id"]:
                    continue
                for a in attrs:
                    if self._score(f, a, modes):
                        ids = [
                            c for c in f["source_chunk_ids"] if 200 < int(c.rsplit(":", 1)[1]) < 400
                        ]
                        out.setdefault((m, a), []).extend(ids)
        return {k: list(dict.fromkeys(v)) for k, v in out.items()}

    def lookup(self, query: str, models: list[str]) -> list[str]:
        models = [m for m in dict.fromkeys(models) if m in self.by_model]
        attrs, modes = self.parse(query)
        if not models or not attrs:
            return []
        ordered: list[tuple[int, str]] = []
        compare_ids: list[str] = []
        for m in models:
            for f in self.by_model[m]:
                if not f["table_id"]:
                    continue
                score = sum(self._score(f, a, modes) for a in attrs)
                if not score:
                    continue
                for cid in f["source_chunk_ids"]:
                    seq = int(cid.rsplit(":", 1)[1])
                    if 200 < seq < 300:
                        ordered.append((score, cid))
                    elif 300 < seq < 400 and len(models) >= 2:
                        compare_ids.append(cid)
        out: list[str] = list(dict.fromkeys(compare_ids))  # 모델 2개 이상: 비교 행 먼저
        for _, cid in sorted(ordered, key=lambda x: -x[0]):
            if cid not in out:
                out.append(cid)
        return out


class RelationalRetriever:
    def __init__(self, base, index: RelationIndex, max_inject: int = 6, place: str = "after3"):
        if place not in ("front", "after3", "extend"):
            raise ValueError("relation.place 는 front|after3|extend")
        self.base, self.index, self.max_inject, self.place = base, index, max_inject, place

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        hits = self.base.search(query, models, top_k)
        inject_ids = self.index.lookup(query, models)[: self.max_inject]
        if not inject_ids:
            return hits
        ins: list[RetrievalHit] = []
        base_ids = {h.chunk_id for h in hits}
        for cid in inject_ids:
            c = self.index.chunks.get(cid)
            if c is None or cid in {h.chunk_id for h in ins}:
                continue
            ins.append(RetrievalHit(chunk_id=cid, rank=1, score=1.0, document_id=c.document_id, page_start=c.page_start,
                                    page_end=c.page_end, applicable_models=c.applicable_models))  # fmt: skip
        if (
            self.place == "extend"
        ):  # 기존 후보는 그대로 두고 후보 풀만 넓힌다(재정렬 입력용). top_k 를 넘을 수 있다
            merged = list(hits) + [h for h in ins if h.chunk_id not in base_ids]
        else:
            keep = 0 if self.place == "front" else 3  # after3: 기존 상위 3개는 그대로 보호
            head = list(hits[:keep])
            head_ids = {h.chunk_id for h in head}
            ins = [h for h in ins if h.chunk_id not in head_ids]
            ins_ids = {h.chunk_id for h in ins}
            merged = head + ins + [h for h in hits[keep:] if h.chunk_id not in ins_ids]
            merged = merged[:top_k]
        return [h.model_copy(update={"rank": i}) for i, h in enumerate(merged, 1)]


def build_retriever(cfg: dict):
    """retrieval.factory 용. 기존 hybrid 검색기를 만든 뒤 관계 검색으로 감싼다."""
    from brag.retrieve.build_index import load_chunks
    from brag.retrieve.hybrid import build_retriever as build_hybrid

    rel = cfg.get("optimization", {}).get("relation", {})
    base = build_hybrid(cfg)
    chunks = {c.chunk_id: c for c in load_chunks(Path(cfg["data"]["chunks"]))}
    index = RelationIndex(Path(rel["facts"]), chunks)
    return RelationalRetriever(
        base, index, int(rel.get("max_inject", 6)), str(rel.get("place", "after3"))
    )
