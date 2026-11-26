"""문서 구조 복원(FST, 옵트인): 기존 청크에서 절 아래 '표 제목(… 사양)' 순서와 절 계층을 읽어, 구조·순서를 묻는 질문에만 짧은 '구성 순서' 근거 단위를 추가한다.
- 입력은 기존 청크 파일(조각/쪽 청크, 신규 청킹·임베딩·PDF 재읽기 없음). 단위 본문은 청크에 실제로 있는 제목 줄과 쪽 번호만 쓴다(추정·요약 없음).
- 질문의 구조 의도(순서·목차·구성 등)와 절 이름(질문에 나온 절 제목)만 사용한다(Gold·qid 없음).
- 근거 전용 단위 ID 는 `…:96xxx`(citation 은 같은 문서·쪽의 색인 청크로 앵커 치환, 부분 앵커).
효과는 FMT 구조 질문(H08·H09) 트레이스가 확보되기 전까지 UNMEASURED 다 — 이 모듈은 '복원 가능성'과 안전성만 검증한다."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from brag.schemas import Chunk, ChunkType

from .text import norm

TABLE_HEAD = re.compile(
    r"^[가-힣A-Za-z/ ()]{2,20}사양$"
)  # scripts/build_subchunks.py 의 표 제목 줄과 같은 규칙
INTENT = re.compile(
    r"(순서|목차|차례|나열|구성|어떤 표|어떤 항목|어떤 절|하위 (?:절|항목|표)|무엇이 있)"
)
MIN_TABLES = 3  # 표 제목이 이만큼 이상일 때만 '구성' 단위를 만든다


class StructureIndex:
    def __init__(self, chunks):
        self.tables = defaultdict(list)  # (문서, 절 경로) -> [(쪽, 제목)] 쪽·줄 순서, 중복 제거
        self.first_page = {}
        self.models = {}
        self.proto = {}
        for c in chunks:
            if c["chunk_type"] == "table_row" or not c.get("section_path"):
                continue
            key = (c["document_id"], c["section_path"].removeprefix("Home > ").strip())
            self.first_page[key] = min(self.first_page.get(key, 10**9), c["page_start"])
            self.models.setdefault(key, c["applicable_models"])
            self.proto.setdefault(key, c)
            for ln in c["text"].split("\n"):
                t = ln.strip()
                if TABLE_HEAD.match(t) and (c["page_start"], t) not in self.tables[key]:
                    self.tables[key].append((c["page_start"], t))
        for k in self.tables:
            self.tables[k].sort(
                key=lambda x: x[0]
            )  # 쪽 오름차순(같은 쪽은 등장 순서 유지: 안정 정렬)

    @classmethod
    def from_jsonl(cls, path):
        return cls(
            json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()
        )

    def match_sections(self, question: str, models: list[str]):
        """질문에 제목이 나온 절(표 제목이 MIN_TABLES 개 이상). 질문 모델이 있으면 모델이 겹치는 문서만. 같은 제목이면 문서마다 하나."""
        qn = norm(question)
        out = []
        for key, tabs in self.tables.items():
            if len(tabs) < MIN_TABLES:
                continue
            title = key[1].split(" > ")[-1]
            if len(norm(title)) < 2 or norm(title) not in qn:
                continue
            if models and not set(models) & set(self.models[key]):
                continue
            out.append(key)
        # 더 구체적인 제목(긴 제목)을 우선, 같은 문서에서는 하나만
        out.sort(key=lambda k: -len(k[1]))
        seen, res = set(), []
        for k in out:
            if k[0] not in seen:
                seen.add(k[0])
                res.append(k)
        return res

    def units(self, question: str, models: list[str], limit: int = 2) -> list[Chunk]:
        if not INTENT.search(question):
            return []
        res = []
        for key in self.match_sections(question, models)[:limit]:
            tabs = self.tables[key]
            body = "\n".join(f"{n}. {t} (PDF {p}쪽)" for n, (p, t) in enumerate(tabs, 1))
            text = f"§ {key[1]} — 구성 순서(쪽 순서)\n{body}"
            base = self.proto[key]
            page = self.first_page[key]
            cid = f"{key[0]}:p{page:04d}:96{int(hashlib.sha256((key[0] + key[1]).encode()).hexdigest()[:6], 16) % 1000:03d}"
            res.append(
                Chunk.model_validate(
                    dict(
                        base,
                        chunk_id=cid,
                        text=text,
                        page_start=page,
                        page_end=page,  # 첫 표가 있는 쪽만(목록이 가리키는 다른 쪽을 덮는 것으로 오인되지 않게)
                        chunk_type=ChunkType.TEXT,
                        model_tag_source="document",
                    )
                )
            )
        return res
