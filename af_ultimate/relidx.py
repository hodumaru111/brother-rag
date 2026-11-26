"""관계 인덱스: AF-02v2 관계(relations.jsonl), #105 공식 각주 링크, 구조 분류 CSV, AF-07d 생성 근거를 읽어
조립 단계가 쓰는 '근거 전용 단위(검색 색인에 없음 → 신규 임베딩 불필요)'를 만든다. 모든 단위 텍스트는 원문 줄 그대로이며 출처 쪽을 갖는다."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

from brag.schemas import Chunk, ChunkType

from .text import BREAD, STEP, norm


def L(p):
    return [json.loads(ln_) for ln_ in open(p, encoding="utf-8")]


NAV = re.compile(r"^\s*(관련 정보|관련 내용:?)\s*$")


def mk(
    base: Chunk, cid: str, text: str, page: int, models=None, ctype=ChunkType.TEXT, tag="table_row"
) -> Chunk:
    return base.model_copy(
        update={
            "chunk_id": cid,
            "text": text,
            "page_start": page,
            "page_end": page,
            "applicable_models": list(models if models is not None else base.applicable_models),
            "chunk_type": ctype,
            "model_tag_source": tag,
        }
    )


def complete_footnote_relations(relations, atoms, evidence, links):
    """Recover verified links only where the complete source anchor survives in an atom."""
    result = list(relations)
    have = {
        (e.get("from"), e.get("link_id")) for e in relations if e.get("type") == "footnote_body"
    }
    for link in links.values():
        if link.get("status") != "VERIFIED" or not link.get("source_anchor"):
            continue
        target = evidence.get(link.get("target_chunk_id"))
        if (
            target is None
            or target.document_id != link.get("document_id")
            or target.page_start != link.get("target_page")
            or not norm(link.get("target_anchor", ""))
            or norm(link["target_anchor"]) not in norm(target.text)
        ):
            continue
        for cid, atom in atoms.items():
            base = evidence.get(cid)
            refs = atom.get("source_refs", {})
            pdf_sha = link.get("evidence", {}).get("pdf_sha256")
            if pdf_sha and refs.get("pdf_sha256") != pdf_sha:
                continue
            marker = str(link.get("footnote_marker", ""))
            declared = {str(f["ref"]) for f in atom.get("fact_metadata", {}).get("footnotes", [])}
            if (
                base is None
                or atom.get("level") != "atomic"
                or marker not in declared
                or base.document_id != link["document_id"]
                or base.page_start != link["source_page"]
                or refs.get("parent_chunk_id") != link.get("source_chunk_id")
                or norm(link["source_anchor"]) not in norm(base.text)
            ):
                continue
            scope = set(link.get("footnote_models") or [])
            if scope and not set(base.applicable_models) <= scope:
                continue
            if (cid, link["link_id"]) not in have:
                result.append(
                    {
                        "type": "footnote_body",
                        "from": cid,
                        "to": target.chunk_id,
                        "link_id": link["link_id"],
                        "marker": marker,
                        "target_anchor": link["target_anchor"],
                        "source": "verified_sidecar_anchor_completion",
                    }
                )
                have.add((cid, link["link_id"]))
    return result


class RelIndex:
    def __init__(self, work: Path, repo: Path, arm: str = "AF-07d"):
        p2 = work / "af" / "p2" / "data"
        rows = L(p2 / arm / "chunks.jsonl")
        pay = {x["chunk_id"]: x["evidence_text"] for x in L(p2 / arm / "evidence_payload.jsonl")}
        self.ev: dict[str, Chunk] = {
            r["chunk_id"]: Chunk.model_validate(dict(r, text=pay.get(r["chunk_id"], r["text"])))
            for r in rows
        }  # 생성 근거(저장소) 텍스트
        self.atoms = {x["chunk_id"]: x for x in L(p2 / "AF-02v2" / "payload.jsonl")}
        self.rel = L(p2 / "AF-02v2" / "relations.jsonl")
        self.links = {
            x["link_id"]: x
            for x in L(repo / "data" / "footnote_links.jsonl")
            if x.get("status") == "VERIFIED"
        }
        self.rel = complete_footnote_relations(self.rel, self.atoms, self.ev, self.links)
        self.struct = {
            (r["doc"], int(r["page"])): r
            for r in csv.DictReader(
                open(work / "af" / "out" / "structure_pages.csv", encoding="utf-8-sig")
            )
        }
        self.fn = defaultdict(list)
        self.head = {}
        self.same_row = defaultdict(list)
        self.nxt = {}
        self.prv = {}
        self.parent = {}
        for e in self.rel:
            t = e["type"]
            if t == "footnote_body":
                self.fn[e["from"]].append(e)
            elif t == "table_heading_on_previous_page":
                self.head[e["from"]] = e
            elif t == "same_row_other_models":
                self.same_row[e["from"]].append(e["to"])
                self.same_row[e["to"]].append(e["from"])
            elif t == "continued_topic":
                self.nxt[e["from"]] = e["to"]
                self.prv[e["to"]] = e["from"]
            elif t == "derived_from":
                self.parent[e["from"]] = e["to"]
        self.conflicts = defaultdict(list)
        for a, b, why in detect_conflicts(self.atoms):
            self.conflicts[a].append((b, why))
            self.conflicts[b].append((a, why))
        self._cache = {}
        self._repo = repo
        self._structure = None

    @property
    def structure(self):
        """문서 구조 색인(FST 옵트인용). 기존 조각 청크 파일이 없으면 None."""
        if self._structure is None:
            from .structure import StructureIndex

            p = Path(self._repo) / "data/processed/chunks_sub400o3p_tf.jsonl"
            self._structure = StructureIndex.from_jsonl(p) if p.is_file() else False
        return self._structure or None

    # ---- 근거 전용 단위 ----
    def footnote_units(self, atom_id: str) -> list[Chunk]:
        out = []
        for e in self.fn.get(atom_id, []):
            key = ("fn", e["link_id"], atom_id)
            if key not in self._cache:
                x = self.links.get(e["link_id"])
                tgt = self.ev.get(e["to"])
                base = self.ev.get(atom_id)
                u = None
                if x and tgt and base:
                    ls = tgt.text.split("\n")
                    a0 = norm(x["target_anchor"])[:12]
                    i = next(
                        (
                            k
                            for k in range(len(ls))
                            if a0 and norm("".join(ls[k : k + 4])).startswith(a0)
                        ),
                        None,
                    )
                    if i is not None:
                        span = int(x.get("target_span_chars") or 0)
                        joined = "\n".join(ls[i:])
                        cut = joined[: max(span, 1)]
                        nl = joined.find("\n", len(cut))
                        cut = (
                            joined if nl < 0 else joined[:nl]
                        )  # #105 가 정의한 글자 구간을 줄 끝까지 완성
                        acc = cut.split("\n")
                        while acc and re.fullmatch(r"\s*\d{1,2}\s*", acc[-1]):
                            acc.pop()  # 다음 각주 번호만 남은 줄 제거
                        u = mk(
                            base,
                            f"{tgt.document_id}:p{tgt.page_start:04d}:91{int(hashlib.sha256(e['link_id'].encode()).hexdigest()[:6], 16) % 1000:03d}",
                            "\n".join(acc),
                            tgt.page_start,
                            base.applicable_models,
                            ChunkType.FOOTNOTE,
                        )
                self._cache[key] = u
            if self._cache[key] is not None:
                out.append(self._cache[key])
        return out

    def heading_unit(self, atom_id: str):
        e = self.head.get(atom_id)
        base = self.ev.get(atom_id)
        if not e or not base or not e.get("heading"):
            return None
        hp = int(e["to"].split(":p")[1][:4])
        if norm(e["heading"]) in norm(base.text):
            return None
        return mk(
            base,
            f"{base.document_id}:p{hp:04d}:92{int(hashlib.sha256(atom_id.encode()).hexdigest()[:6], 16) % 1000:03d}",
            e["heading"],
            hp,
            base.applicable_models,
        )

    def prev_tail(self, parent_id: str, cap: int = 900):
        key = ("prev", parent_id)
        if key in self._cache:
            return self._cache[key]
        pid = self.prv.get(parent_id)
        cur = self.ev.get(parent_id)
        prv = self.ev.get(pid) if pid else None
        u = None
        cs = self.struct.get((cur.document_id, cur.page_start)) if cur else None
        if prv and cur and prv.section == cur.section and cs and cs["continues_steps"] == "True":
            ls = prv.text.split("\n")
            b = max([i for i, ln_ in enumerate(ls) if BREAD.match(ln_)] + [0])
            seg = [ln_ for ln_ in ls[b:] if not NAV.match(ln_)]
            while seg and not seg[-1].strip():
                seg.pop()
            if seg and sum(len(ln_) for ln_ in seg) > cap:
                k = len(seg)
                n = 0
                while k > 0 and n + len(seg[k - 1]) <= cap:
                    k -= 1
                    n += len(seg[k])
                j = next((t for t in range(k, len(seg)) if STEP.match(seg[t])), k)
                seg = seg[j:]
            if seg:
                u = mk(
                    cur,
                    f"{prv.document_id}:p{prv.page_start:04d}:94{int(hashlib.sha256(parent_id.encode()).hexdigest()[:6], 16) % 1000:03d}",
                    "\n".join(seg),
                    prv.page_start,
                    cur.applicable_models,
                    ChunkType.PROCEDURE,
                    tag=cur.model_tag_source,
                )
        self._cache[key] = u
        return u

    def next_head(self, parent_id: str, cap: int = 700):
        key = ("next", parent_id)
        if key in self._cache:
            return self._cache[key]
        nid = self.nxt.get(parent_id)
        cur = self.ev.get(parent_id)
        nx = self.ev.get(nid) if nid else None
        u = None
        ns_ = self.struct.get((nx.document_id, nx.page_start)) if nx else None
        if nx and cur and nx.section == cur.section and ns_ and ns_["continues_steps"] == "True":
            seg = []
            n = 0
            for i, ln_ in enumerate(nx.text.split("\n")):
                if (i > 0 and BREAD.match(ln_)) or NAV.match(ln_):
                    break
                seg.append(ln_)
                n += len(ln_)
                if n >= cap:
                    break
            while seg and not seg[-1].strip():
                seg.pop()
            if seg:
                u = mk(
                    cur,
                    f"{nx.document_id}:p{nx.page_start:04d}:95{int(hashlib.sha256(parent_id.encode()).hexdigest()[:6], 16) % 1000:03d}",
                    "\n".join(seg),
                    nx.page_start,
                    cur.applicable_models,
                    ChunkType.PROCEDURE,
                    tag=cur.model_tag_source,
                )
        self._cache[key] = u
        return u

    def evidence_only_index(self) -> tuple[dict, set]:
        """근거 전용 단위(91 각주·92 표 제목·94/95 절차 앞뒤)를 전부 미리 만들어 {ID: 본문 청크}로 돌려준다(오프라인 본문 조회용).
        ID 는 내용 해시의 3자리 나머지라 드물게 같은 쪽에서 충돌할 수 있다 → 충돌 ID 는 두 번째 반환값(ambiguous)으로 분리하고 본문을 확정하지 않는다."""
        found: dict = {}
        amb: set = set()

        def put(u):
            if u is None:
                return
            old = found.get(u.chunk_id)
            if old is not None and old.text != u.text:
                amb.add(u.chunk_id)
            found.setdefault(u.chunk_id, u)

        for aid in self.atoms:
            for u in self.footnote_units(aid):
                put(u)
            put(self.heading_unit(aid))
        for cid in self.ev:
            if cid.endswith(":0001"):
                put(self.prev_tail(cid))
                put(self.next_head(cid))
        return found, amb

    def is_procedure_page(self, parent_id: str) -> bool:
        c = self.ev.get(parent_id)
        if not c:
            return False
        s = self.struct.get((c.document_id, c.page_start))
        return bool(s) and s["kind"] in ("procedure", "troubleshooting")


def detect_conflicts(atoms: dict):
    """서로 다른 행이 같은 (항목·하위 항목)에 대해 적용 모델이 겹치면서 같은 단위의 값이 다른 원자 쌍. 문항·값 특수 처리 없음.
    결과는 '충돌 후보(REVIEW)'이며 어느 값이 맞는지 판정하지 않는다."""
    by = defaultdict(list)
    for cid, p in atoms.items():
        fm = p["fact_metadata"]
        q = [
            (x.get("unit"), x.get("value"))
            for x in (fm.get("quantities") or [])
            if x.get("value") is not None
        ]
        if not q or not fm.get("item"):
            continue
        sub = " ".join(
            ((s.get("text") or "") if isinstance(s, dict) else str(s))
            for s in fm.get("sub_labels") or []
        )
        cond = norm(" ".join((c.get("text") or "") for c in (fm.get("conditions") or [])))
        by[(norm(fm["item"]), norm(sub), norm(fm.get("table") or ""), cond)].append(
            (
                cid,
                set(fm.get("target_models") or []),
                p["fact_metadata"].get("conditions") or [],
                q,
                p["source_refs"]["page"],
                fm.get("value"),
            )
        )
    out = []
    for _key, lst in by.items():
        for i in range(len(lst)):
            for j in range(i + 1, len(lst)):
                a, b = lst[i], lst[j]
                if (
                    not (a[1] & b[1])
                    or a[0].rsplit(":", 1)[0] == b[0].rsplit(":", 1)[0]
                    and a[5] == b[5]
                ):
                    continue
                ua = {u: v for u, v in a[3]}
                ub = {u: v for u, v in b[3]}
                if any(u in ub and ub[u] != v for u, v in ua.items()) and a[0] != b[0]:
                    out.append((a[0], b[0], "same_item_overlapping_models_different_value"))
    return out
