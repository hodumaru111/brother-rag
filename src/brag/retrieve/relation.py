"""PR-TableRAG 관계 검색 옵션 (기존 검색을 대체하지 않고 위에 얹는 래퍼).

설정(config)에서 retrieval.factory 를 'exp_day5.relation_retrieval:build_retriever' 로 지정하면 켜진다. 끄면 기존 그대로.

원리 (논문 아이디어를 이 프로젝트 데이터에 맞춘 것이며 논문 방법 전체의 재현이 아니다)
- Schema-aware : 질문에서 (명시된 모델, 요구 사양 항목, 측정 모드 조건)을 읽는다. 항목 동의어는 아래 LEXICON 하나뿐이며
  브로슈어 항목명·기존 설명서 용어에서 만든다. qid·문항별 규칙은 없다.
- Cell-aware   : 관계 사실 저장소(facts.jsonl)에서 (모델 × 항목 × 모드) 셀을 직접 찾아 그 사실의 청크를 후보에 주입한다.
  질문에 모델이 둘 이상이면 같은 조건의 비교 행 청크도 주입한다.
- Cross-document (옵션 cross_doc): 질문이 (a) 브로슈어·설명서를 함께 언급하거나 (b) 사양과 함께 절차("어떻게 설정/변경…", 방법, 절차)를
  묻고, 관계 검색이 브로슈어 사양 칸을 찾았을 때만, 같은 모델의 설명서·QSG 청크를 검색해 검증된 것만 후보 풀 끝에 더한다.
  검증: 질문 모델이 청크 적용 모델에 있고, 질문에서 인식한 항목어(예: 토너, 소음)가 청크 본문에 있다. 하나라도 어긋나면 연결하지 않는다.
  사양 조건만 묻는 질문에는 설명서 근거를 더하지 않는다. LLM 호출 없음(검색 1회 추가).
안전장치
- 질문에 대상 모델이 없거나(임의로 모델을 좁히지 않는다), 항목이 하나도 인식되지 않으면 기존 결과를 그대로 돌려준다.
- 주입 개수는 max_inject 로 제한하고, 기존 후보는 뒤에서 밀려날 뿐 삭제하지 않는다(top_k 안에서만).
- 주입은 근거 후보의 추가일 뿐 답을 정하지 않는다. LLM 호출 없음.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from brag.reason.match import asked_dims, compatible, fact_dims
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


SOURCE_BROCHURE = re.compile(r"브로슈어|카탈로그|제품\s*소개서")
SOURCE_MANUAL = re.compile(r"설명서|매뉴얼|가이드")
# "설명서가 아니라 브로슈어 기준" 처럼 설명서를 배제한 질문에는 설명서를 연결하지 않는다
NEGATED_MANUAL = re.compile(
    r"(?:설명서|매뉴얼|가이드)\s*(?:가|는|이|은)?\s*(?:아니라|아닌|말고|제외|대신|빼고|뺀)"
)
# 빠른 설정 가이드(QSG) 를 물은 경우에만 qsg_ 문서를 허용한다('사용자 설명서' 질문에는 제외)
# 설명서 쪽 검색에는 출처 지시어를 뺀다('브로슈어' 가 브로슈어 청크의 출처 문구와 맞아 검색을 지배하는 것을 막는다)
SOURCE_WORDS = re.compile(
    r"(?:브로슈어|카탈로그|제품\s*소개서|사용자\s*설명서|설명서|매뉴얼|가이드)\s*(?:와|과|가|를|을|은|는|에서|에는|의|각각|기준(?:으로)?)*"
)
QSG_CUE = re.compile(r"QSG|빠른\s*(?:설정|시작)|퀵|간편\s*설정|가이드")
# "어떻게 되나요" 같은 일반 어미는 절차 요구가 아니다. 동작을 뜻하는 말이 뒤따를 때만 절차로 본다
PROCEDURE = re.compile(
    r"어떻게\s*(?:설정|변경|교체|바꾸|사용|하|켜|끄|연결|등록|해|취소|확인하|조정)|방법|절차|하려면|하는\s*법|순서"
)


def resolve_data_path(p: str | Path) -> Path:
    """설정의 데이터 경로 해석: 절대 경로 → 현재 폴더 기준 → 저장소 루트 기준 → $BRAG_DATA_ROOT 기준 순.

    facts 파일처럼 저장소 밖(.gitignore) 파생 데이터의 경로를 실행 위치와 무관하게 이식할 수 있게 한다.
    """
    q = Path(p)
    if q.is_absolute():
        return q
    roots = [Path.cwd(), Path(__file__).resolve().parents[3]]
    if os.environ.get("BRAG_DATA_ROOT"):
        roots.append(Path(os.environ["BRAG_DATA_ROOT"]))
    for r in roots:
        if (r / q).exists():
            return r / q
    raise FileNotFoundError(
        f"데이터 파일을 찾을 수 없습니다: {p} (탐색: {', '.join(map(str, roots))})"
    )


def compact(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


class RelationIndex:
    def __init__(self, facts_path: Path, chunks_by_id: dict, strict: bool = False):
        # strict(optimization.relation.strict_match): 질문이 묻는 속성 차원과 맞지 않는 사실은 주입하지 않는다(brag.reason.match)
        self.strict = strict
        self.last_excluded: list[tuple[str, str]] = []
        self.facts = [
            json.loads(ln)
            for ln in facts_path.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        self.chunks = chunks_by_id
        self.by_model: dict[str, list[dict]] = {}
        for f in self.facts:
            self.by_model.setdefault(f["model"], []).append(f)
        self.brochure_docs = {f["document_id"] for f in self.facts if f.get("document_id")}

    def terms(self, query: str) -> list[str]:
        """질문에서 인식한 사양 항목어(공백 제거). 설명서 청크가 같은 항목을 다루는지 확인하는 데만 쓴다."""
        out: list[str] = []
        for _, rx, *_ in LEXICON:
            m = re.search(rx, query, re.IGNORECASE)
            if m and len(compact(m.group(0))) >= 2:
                out.append(compact(m.group(0)).lower())
        return list(dict.fromkeys(out))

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

    def _scope_ok(self, models: list[str]) -> bool:
        """strict: 질문 모델이 모두 사실 저장소(브로슈어) 범위 안일 때만 주입한다. 일부 모델이 범위 밖이면(예: 브로슈어에 없는 모델과 함께 묻는
        설명서 질문) 사실 청크가 설명서 근거를 밀어내지 않도록 주입하지 않는다(부분 범위 질문의 결론 확정 방지)."""
        out = [m for m in dict.fromkeys(models) if m not in self.by_model]
        if out:
            self.last_excluded.append((",".join(out), "model_not_in_store"))
        return not out

    def _dims_ok(self, f: dict, asked: set[str]) -> bool:
        ok = compatible(
            asked, fact_dims(f["attribute_normalized"], f.get("unit"), f.get("value_raw", ""))
        )
        if not ok:
            self.last_excluded.append((f.get("fact_id", ""), "dim_mismatch"))
        return ok

    def cells(self, query: str, models: list[str]) -> dict[tuple[str, str], list[str]]:
        """질문이 요구하는 칸 {(모델, 항목): [그 칸을 담은 사실·비교 행 청크 ID]}. 모델·항목이 불확실하면 빈 dict."""
        if self.strict and not self._scope_ok(models):
            return {}
        models = [m for m in dict.fromkeys(models) if m in self.by_model]
        attrs, modes = self.parse(query)
        out: dict[tuple[str, str], list[str]] = {}
        asked = asked_dims(query) if self.strict else set()
        for m in models:
            for f in self.by_model[m]:
                if not f["table_id"]:
                    continue
                for a in attrs:
                    if self._score(f, a, modes) and (not self.strict or self._dims_ok(f, asked)):
                        ids = [
                            c for c in f["source_chunk_ids"] if 200 < int(c.rsplit(":", 1)[1]) < 400
                        ]
                        out.setdefault((m, a), []).extend(ids)
        return {k: list(dict.fromkeys(v)) for k, v in out.items()}

    def lookup(self, query: str, models: list[str]) -> list[str]:
        if self.strict and not self._scope_ok(models):
            return []
        models = [m for m in dict.fromkeys(models) if m in self.by_model]
        attrs, modes = self.parse(query)
        if not models or not attrs:
            return []
        ordered: list[tuple[int, str]] = []
        compare_ids: list[str] = []
        asked = asked_dims(query) if self.strict else set()
        self.last_excluded = []
        for m in models:
            for f in self.by_model[m]:
                if not f["table_id"]:
                    continue
                score = sum(self._score(f, a, modes) for a in attrs)
                if not score:
                    continue
                if self.strict and not self._dims_ok(f, asked):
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
    """기존 검색기(운영: RuleReranker(Hybrid)) 위에 얹는 래퍼. search_stages 를 지원해 운영 파이프라인 구조를 그대로 둔다.

    place: front/after3/extend(검색 단독 평가용), prepend(운영용: 주입 사실을 맨 앞에, 기존 후보는 하나도 지우지 않음)
    """

    def __init__(self, base, index: RelationIndex, max_inject: int = 6, place: str = "after3",
                 cross_doc: bool = False, max_link: int = 2, link_pool: int = 60):  # fmt: skip
        if place not in ("front", "after3", "extend", "prepend"):
            raise ValueError("relation.place 는 front|after3|extend|prepend")
        self.base, self.index, self.max_inject, self.place = base, index, max_inject, place
        self.cross_doc, self.max_link, self.link_pool = cross_doc, max_link, link_pool
        self.last_trace: dict = {}

    def __getattr__(self, name):  # find_vector_index 등이 base 안쪽 검색기를 찾을 수 있게 위임
        if name in ("base", "index"):
            raise AttributeError(name)
        return getattr(self.base, name)

    def manual_links(self, query: str, models: list[str]) -> list[RetrievalHit]:
        """브로슈어 사양 + 설명서 근거가 함께 필요한 질문에서 같은 모델 설명서 청크를 검증해 고른다. 불확실하면 []."""
        if not self.cross_doc or not models or not self.index.cells(query, models):
            return []
        if NEGATED_MANUAL.search(query):
            return []
        wants_both = SOURCE_BROCHURE.search(query) and SOURCE_MANUAL.search(query)
        if not (wants_both or PROCEDURE.search(query)):
            return []  # 사양 조건만 있는 질문: 절차·설명서 근거를 더하지 않는다
        user_manual_only = bool(wants_both and not QSG_CUE.search(query))
        terms = self.index.terms(query)
        hyb = getattr(self.base, "hybrid", self.base)
        out: list[RetrievalHit] = []
        pages: set[tuple[str, int]] = set()
        link_query = re.sub(r"\s+", " ", SOURCE_WORDS.sub(" ", query)).strip() or query
        for h in hyb.search(link_query, models, self.link_pool):
            c = self.index.chunks.get(h.chunk_id)
            if c is None or c.document_id in self.index.brochure_docs:
                continue
            if user_manual_only and c.document_id.startswith("qsg_"):
                continue
            if (c.document_id, c.page_start) in pages:
                continue  # 서로 다른 쪽의 근거를 잇는다(같은 쪽 조각 중복 방지)
            if not set(models) & set(c.applicable_models):
                continue  # 모델이 맞지 않으면 기능명이 같아도 연결하지 않는다
            body = compact(c.text).lower()
            if terms and not any(t in body for t in terms):
                continue  # 항목이 다르면 연결하지 않는다
            out.append(h)
            pages.add((c.document_id, c.page_start))
            if len(out) >= self.max_link:
                break
        return out

    def _apply(
        self, query: str, models: list[str], hits: list[RetrievalHit], top_k: int
    ) -> list[RetrievalHit]:
        inject_ids = self.index.lookup(query, models)[: self.max_inject]
        links = self.manual_links(query, models)
        self.last_trace = {  # 주입 사유·제외 사유 기록(진단용, handoff_eval g1)
            "injected": list(inject_ids),
            "excluded": list(self.index.last_excluded),
            "place": self.place,
        }
        if not inject_ids and not links:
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
        elif self.place == "prepend":  # 운영: 사실 칸을 앞에(보충 칸 우선권), 기존 후보 전부 유지
            ins = [h for h in ins if h.chunk_id not in base_ids]
            merged = ins + list(hits)
        else:
            keep = 0 if self.place == "front" else 3  # after3: 기존 상위 3개는 그대로 보호
            head = list(hits[:keep])
            head_ids = {h.chunk_id for h in head}
            ins = [h for h in ins if h.chunk_id not in head_ids]
            ins_ids = {h.chunk_id for h in ins}
            merged = head + ins + [h for h in hits[keep:] if h.chunk_id not in ins_ids]
            merged = merged[:top_k]
        have = {h.chunk_id for h in merged}
        merged = merged + [
            h for h in links if h.chunk_id not in have
        ]  # 설명서 연결 근거는 후보 풀 끝에(재정렬이 고른다)
        return [h.model_copy(update={"rank": i}) for i, h in enumerate(merged, 1)]

    def search_stages(self, query: str, models: list[str], top_k: int):
        base_stages = getattr(self.base, "search_stages", None)
        if not callable(base_stages):
            raise AttributeError("search_stages")
        from brag.schemas import FINAL_STAGE_ORDER

        stages = dict(base_stages(query, models, top_k))
        final = next(st for st in FINAL_STAGE_ORDER if st in stages)
        stages[final] = self._apply(query, models, stages[final], top_k)
        return stages

    def search(self, query: str, models: list[str], top_k: int) -> list[RetrievalHit]:
        if callable(getattr(self.base, "search_stages", None)):
            from brag.schemas import FINAL_STAGE_ORDER

            stages = self.search_stages(query, models, top_k)
            return stages[next(st for st in FINAL_STAGE_ORDER if st in stages)]
        return self._apply(query, models, self.base.search(query, models, top_k), top_k)


def build_retriever(cfg: dict):
    """retrieval.factory 용. 운영 검색기(설정에 rerank 단계가 있으면 RuleReranker(Hybrid))를 만든 뒤 관계 검색으로 감싼다."""
    from brag.retrieve.build_index import load_chunks
    from brag.retrieve.hybrid import build_retriever as build_hybrid

    rel = cfg.get("optimization", {}).get("relation", {})
    if "rerank" in (cfg["retrieval"].get("stages") or []):
        from brag.retrieve.rerank import build_retriever as build_rule

        base = build_rule(cfg)
    else:
        base = build_hybrid(cfg)
    chunks = {c.chunk_id: c for c in load_chunks(Path(cfg["data"]["chunks"]))}
    index = RelationIndex(
        resolve_data_path(rel["facts"]), chunks, strict=bool(rel.get("strict_match", False))
    )
    return RelationalRetriever(
        base,
        index,
        int(rel.get("max_inject", 6)),
        str(rel.get("place", "after3")),
        cross_doc=bool(rel.get("cross_doc", False)),
        max_link=int(rel.get("max_link", 2)),
        link_pool=int(rel.get("link_pool", 60)),
    )
