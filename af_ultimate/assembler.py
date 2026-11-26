"""AF-08~AF-13 컨텍스트 조립기. 입력은 질문·질문 속 모델·파이프라인이 고른 근거 청크·(선택) 병합 검색 후보뿐이다(Gold·qid 없음).
각 기술은 플래그로 독립 on/off 한다: F08 각주·충돌, F09 관계 확장, F10 중복·복원, F11 절차 연속, F12 동적 컨텍스트, F13 충족 검증(+원본 fallback),
F14 근거 보존(옵트인): 검색 상위 K 근거가 '검색 밖에서 들어온 슬롯'(문서 보장·모델 슬롯)에 밀려난 경우, 모델 커버리지를 해치지 않고 같은 예산(글자 수) 안일 때만 되돌린다.
모든 근거 전용 단위는 원문 줄 그대로이며 출처 쪽·원본 ID(dropped/sources)를 보존한다. 검색 색인에 없는 단위만 추가하므로 신규 임베딩이 필요 없다."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .relidx import RelIndex
from .rules import classify
from .text import BREAD, fact_atoms, nlines, norm
from .verify import verify_context

PRESETS = {  # 질문 유형별 (최소, 최대) 근거 개수. 확신 있는 경우에만 최소까지 줄인다(상위 kmin 개는 항상 유지).
    "accuracy": {
        "spec": (5, 8),
        "compare": (6, 8),
        "complex": (7, 8),
        "howto": (7, 8),
        "troubleshoot": (7, 8),
        "general": (8, 8),
    },
    "balanced": {
        "spec": (4, 8),
        "compare": (5, 8),
        "complex": (6, 8),
        "howto": (6, 8),
        "troubleshoot": (6, 8),
        "general": (8, 8),
    },
    "lite": {
        "spec": (3, 8),
        "compare": (4, 8),
        "complex": (5, 8),
        "howto": (5, 8),
        "troubleshoot": (5, 8),
        "general": (6, 8),
    },
}
EXPANSION_CHAR_CAP = 1400


@dataclass
class Unit:
    chunk: object
    origin: str = "base"
    sources: list = field(default_factory=list)
    dropped: list = field(default_factory=list)

    @property
    def id(self):
        return self.chunk.chunk_id

    @property
    def is_atom(self):
        return self.id.rsplit(":", 1)[1].startswith("2")

    @property
    def is_parent(self):
        return self.id.endswith(":0001")


@dataclass
class Result:
    units: list
    log: dict


class Assembler:
    def __init__(self, rel: RelIndex, flags: set, preset: str = "balanced"):
        self.rel, self.flags, self.preset = rel, set(flags), preset

    # ---------- 공통 ----------
    def _facts(self, units):
        s = set()
        for u in units:
            s |= fact_atoms(u.chunk.text)
        return s

    def _strong_cover(self, units, models, n):
        cov = set()
        for u in units:
            c = u.chunk
            for m in models:
                if m in c.applicable_models and (
                    c.model_tag_source == "table_row" or m in c.text or n == 1
                ):
                    cov.add(m)
        return cov

    def _line_idx_norms(self, atom_id):
        p = self.rel.atoms.get(atom_id)
        return None if p is None else p["source_refs"]["line_idxs"]

    # ---------- F10: 중복 제거·부모 복원 ----------
    def _f10(self, units, log):
        before = self._facts(units)
        lines = {u.id: set(nlines(u.chunk.text)) for u in units}
        kept = []
        drop = []
        for i, u in enumerate(units):
            sub = None
            if u.is_atom:
                for j, v in enumerate(units):
                    if (
                        i != j
                        and v.id not in {d[0] for d in drop}
                        and lines[u.id]
                        and lines[u.id] <= lines[v.id]
                        and (len(lines[v.id]) > len(lines[u.id]) or j < i)
                    ):
                        sub = v
                        break
            if sub is not None:
                drop.append((u.id, sub.id))
                sub.dropped.append({"id": u.id, "reason": "subsumed"})
                log["dropped"].append({"id": u.id, "by": sub.id, "reason": "subsumed"})
            else:
                kept.append(u)
        # 잔여 부모: 같은 부모의 원자가 이미 컨텍스트에 있으면 원자가 덮는 줄만 부모에서 제거(다른 행·설명은 유지)
        for u in kept:
            if not u.is_parent:
                continue
            atoms = [a for a in kept if a.is_atom and self.rel.parent.get(a.id) == u.id]
            if not atoms:
                continue
            covered = set()
            for a in atoms:
                covered |= {x for x in nlines(a.chunk.text)}
            rows = [ln_ for ln_ in u.chunk.text.split("\n")]
            resid = [
                ln_
                for ln_ in rows
                if not ln_.strip() or norm(ln_) not in covered or BREAD.match(ln_)
            ]
            while resid and not resid[-1].strip():
                resid.pop()
            meaningful = sum(len(ln_) for ln_ in resid if ln_.strip() and not BREAD.match(ln_))
            new = u.chunk.model_copy(update={"text": "\n".join(resid)}) if resid else None
            if new is not None and meaningful >= 15:
                u2 = Unit(
                    new,
                    "residual_parent",
                    [u.id],
                    u.dropped + [{"id": a.id, "reason": "lines_in_atom"} for a in atoms],
                )
            else:
                u2 = None  # 잔여가 의미 없으면 부모 제거(원자가 그 내용을 이미 담음)
            test = [x for x in kept if x is not u] + ([u2] if u2 else [])
            if self._facts(test) >= self._facts(kept):  # 정보 손실이 없을 때만 채택
                kept = test
                log["residual"].append(
                    {
                        "parent": u.id,
                        "removed_lines": len(rows) - len(resid),
                        "dropped_parent": u2 is None,
                    }
                )
            else:
                log["residual_rejected"].append(u.id)
        if self._facts(kept) < before:
            kept = units
            log["f10_fallback"] = True  # 최종 안전장치
        return kept

    # ---------- F12: 동적 컨텍스트 (확신 기반) ----------
    @staticmethod
    def _qtokens(q):
        stop = {
            "얼마",
            "무엇",
            "인가요",
            "어떻게",
            "가능",
            "해주세요",
            "알려",
            "각각",
            "몇",
            "하나요",
            "있나요",
            "되나요",
            "경우",
            "때",
        }
        out = set()
        for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", re.sub(r"(?:HL|DCP|MFC)-\w+", " ", q)):
            t = (
                re.sub(r"(은|는|이|가|을|를|의|에서|에|와|과|로|도|만|인가요|입니까|인지)$", "", t)
                if len(t) > 2
                else t
            )
            if len(t) >= 2 and t not in stop:
                out.add(norm(t))
        return out

    def _protected(self, units, q, c):
        """질문에 대한 어휘 일치가 확실한 근거(원자: 항목 토큰이 모두 질문에 있음 / 절차 쪽: 절 제목 토큰이 질문에 있음)."""
        qn = norm(q)
        out = []
        for u in units:
            if u.is_atom:
                p = self.rel.atoms.get(u.id)
                if not p:
                    continue
                fm = p["fact_metadata"]
                item = [
                    norm(x) for x in re.findall(r"[0-9A-Za-z가-힣]{2,}", (fm.get("item") or ""))
                ]
                if item and all(
                    t in qn or any(t in qt or qt in t for qt in self._qtokens(q)) for t in item
                ):
                    out.append(u)
            elif u.is_parent or u.origin == "residual_parent":
                sec = [norm(x) for x in re.findall(r"[0-9A-Za-z가-힣]{2,}", u.chunk.section or "")]
                if sec and sum(1 for t in sec if t in qn) / len(sec) >= 0.99:
                    out.append(u)
        return out

    def _f12(self, units, cands, q, c, log):
        kmin, kmax = PRESETS[self.preset][c["type"]]
        models = c["models"]
        prot = self._protected(units, q, c)
        chosen = []
        confident = bool(prot)
        asks = len(
            [
                x
                for x in re.split(r"[?？.]\s*", q)
                if re.search(r"(가요|나요|까요|세요|주세요|인지|은요|는요|니까)\s*$", x.strip())
                or "알려" in x
            ]
        )
        asks = max(asks, len(re.findall(r"(몇|얼마|무엇|어떻게|어느|어디|언제)", q)))
        if asks >= 2 or c["type"] == "general":
            confident = False  # 여러 항목을 묻는 질문·유형 불명은 줄이지 않는다
        if confident and models and c["type"] in ("spec", "compare", "complex"):
            confident = not (
                set(models)
                - self._strong_cover([u for u in prot if u.is_atom], models, len(models))
            )
        if (
            confident
            and c["type"] in ("spec", "compare", "complex")
            and not any(u.is_atom for u in prot)
        ):
            confident = False
        if confident:
            keep = {u.id for u in prot} | {units[0].id}
            chosen = [u for u in units if u.id in keep]
            for u in units:  # 최소 개수까지 순위대로 채움
                if len(chosen) >= kmin:
                    break
                if u.id not in keep:
                    chosen.append(u)
            chosen = [u for u in units if u in chosen][: max(kmax, len(prot) + 1)]
        else:
            chosen = list(units)  # 확신이 없으면 줄이지 않는다
        # kmax is a soft F12 target, not a hard final-context limit.
        # Preserve all selected evidence; distinguish intentional exceptions in the audit.
        overflow = max(0, len(chosen) - kmax)
        overflow_reason = None
        if overflow:
            overflow_reason = "protected_evidence" if confident else "low_confidence_keep_all"
        log["dyn"] = {
            "type": c["type"],
            "confident": confident,
            "protected": len(prot),
            "kmin": kmin,
            "kmax": kmax,
            "selected": len(chosen),
            "of": len(units),
            "overflow": overflow,
            "overflow_reason": overflow_reason,
        }
        return chosen

    # ---------- 확장 ----------
    def _expand(self, units, q, c, log):
        out = list(units)
        have = {u.id for u in out}
        extra = 0

        def add(chunk, origin, src, pos=None):
            nonlocal extra
            if (
                chunk is None
                or chunk.chunk_id in have
                or extra + len(chunk.text) > EXPANSION_CHAR_CAP
            ):
                return False
            u = Unit(chunk, origin, [src])
            (out.insert(pos, u) if pos is not None else out.append(u))
            have.add(chunk.chunk_id)
            extra += len(chunk.text)
            log["added"].append(
                {"id": chunk.chunk_id, "origin": origin, "for": src, "page": chunk.page_start}
            )
            return True

        if "FST" in self.flags and getattr(self.rel, "structure", None):
            for su in self.rel.structure.units(
                q, c["models"]
            ):  # 구조·순서를 묻는 질문에만(본문은 기존 청크의 제목 줄)
                add(su, "structure", "question", 0)
        spec_like = c["type"] in ("spec", "compare", "complex") or c["table_footnote"]
        atoms = [u for u in units if u.is_atom]
        if "F08" in self.flags and spec_like:
            for u in atoms:
                for f in self.rel.footnote_units(u.id):
                    add(f, "footnote", u.id)
            seen_c = set()
            for u in atoms:
                for pid, _why in self.rel.conflicts.get(u.id, []):
                    if pid in seen_c or pid in have or pid not in self.rel.ev:
                        continue
                    pa = self.rel.ev[pid]
                    if c["models"] and not set(c["models"]) & set(pa.applicable_models):
                        continue
                    seen_c.add(pid)
                    add(pa, "conflict_candidate", u.id)
        if "F09" in self.flags and spec_like:
            if c["n_models"] >= 2:
                cov = self._strong_cover(out, c["models"], c["n_models"])
                n_add = 0
                for u in atoms:
                    for pid in self.rel.same_row.get(u.id, []):
                        pa = self.rel.ev.get(pid)
                        if pa is None or n_add >= 2:
                            continue
                        miss = (set(c["models"]) - cov) & set(pa.applicable_models)
                        if miss and add(pa, "same_row_other_model", u.id):
                            cov |= miss
                            n_add += 1
            for u in atoms:
                h = self.rel.heading_unit(u.id)
                if h is not None:
                    add(h, "table_heading_prev_page", u.id, out.index(u))
        if (
            "F11" in self.flags
            and c["type"] in ("howto", "troubleshoot")
            and not (c["type"] == "spec")
        ):
            n = 0
            for u in list(out):
                pid = (
                    u.chunk.chunk_id
                    if u.is_parent
                    else (u.sources[0] if u.origin == "residual_parent" else None)
                )
                if pid is None or not self.rel.is_procedure_page(pid) or n >= 2:
                    continue
                pt = self.rel.prev_tail(pid)
                nh = self.rel.next_head(pid)
                if pt is not None and add(pt, "procedure_prev_tail", pid, out.index(u)):
                    n += 1
                if nh is not None and add(nh, "procedure_next_head", pid, out.index(u) + 1):
                    n += 1
        return out

    # ---------- 메인 ----------
    def _qrel(self, text, question):
        """질문 핵심어(모델 코드·조사 제외 토큰) 중 본문에 있는 비율. 질문·본문만 사용(Gold 없음)."""
        qt = self._qtokens(question)
        n = norm(text)
        return sum(t in n for t in qt) / len(qt) if qt else 0.0

    # ---------- F14: 근거 보존(검색 상위 K 근거가 밀려난 경우 복원) ----------
    def _f14(self, units, cands, ranked_ids, models, log, question=None, guard=False):
        """검색 순위 상위 K(=입력 근거 수) 밖에서 들어온 단위(문서 보장·모델 슬롯 등)가 상위 K 근거를 밀어냈다면, 그 단위를 밀려난 근거로 바꾼다.
        바꾸는 조건(모두 만족): 질문 모델 커버리지가 줄지 않음 · 밀려난 근거가 질문 모델에 적용됨 · 전체 글자 수가 늘지 않음. 규칙은 질문·검색 순위·모델 태그만 사용한다(Gold·qid 없음)."""
        info = log["f14"] = {"swapped": [], "kept": [], "skipped": []}
        if not ranked_ids or not cands:
            info["skipped"].append("no_ranked_ids_or_cands")
            return units
        k = len(units)
        core = list(ranked_ids[:k])
        core_set = set(core)
        injected = [u for u in units if u.id not in core_set]
        pos = {cid: i for i, cid in enumerate(core)}
        displaced = sorted(
            (c for c in cands if c.chunk_id in core_set), key=lambda c: pos[c.chunk_id]
        )
        if not injected or not displaced:
            return units
        n = len(models)
        out = list(units)
        total = sum(len(u.chunk.text) for u in out)
        for d in displaced:
            if not injected:
                break
            if models and not set(models) & set(d.applicable_models):
                info["skipped"].append({"id": d.chunk_id, "why": "model_mismatch"})
                continue
            u = injected[0]  # 가장 먼저(앞쪽) 들어온 비검색 단위부터
            rest = [x for x in out if x is not u]
            if not self._strong_cover(rest + [Unit(d)], models, n) >= self._strong_cover(
                out, models, n
            ):
                info["kept"].append({"id": u.id, "why": "model_coverage"})
                injected.pop(0)
                continue
            if (
                guard
                and question
                and self._qrel(u.chunk.text, question) > self._qrel(d.text, question)
            ):
                # F14Q: 슬롯(문서 보장·QSG 등)이 밀려난 근거보다 질문과 더 관련 있으면 되돌리지 않는다(문서 커버리지 보호)
                info["kept"].append({"id": u.id, "why": "question_relevance"})
                injected.pop(0)
                continue
            new_total = total - len(u.chunk.text) + len(d.text)
            if new_total > total:
                info["skipped"].append({"id": d.chunk_id, "why": "budget", "by": u.id})
                continue
            i = out.index(u)
            out[i] = Unit(d, "f14_restored", [d.chunk_id], [{"id": u.id, "reason": "f14_swap"}])
            total = new_total
            injected.pop(0)
            info["swapped"].append({"out": u.id, "in": d.chunk_id})
        return out

    def assemble(
        self,
        question: str,
        models: list,
        chunks: list,
        cands: list | None = None,
        ranked_ids: list | None = None,
    ) -> Result:
        c = classify(question)
        base = [Unit(ch, "base", [ch.chunk_id]) for ch in chunks]
        log = {
            "type": c["type"],
            "dropped": [],
            "added": [],
            "residual": [],
            "residual_rejected": [],
            "fallback": False,
            "issues": [],
        }
        units = list(base)
        stages = log["stage_ids"] = {"base": [u.id for u in units]}  # 단계별 근거 ID(진단용)
        if "F14" in self.flags or "F14Q" in self.flags:
            units = self._f14(
                units, cands or [], ranked_ids, c["models"], log, question, "F14Q" in self.flags
            )
            stages["f14"] = [u.id for u in units]
            base = list(units)  # F13 의 '원본' 기준은 F14 복원 이후 컨텍스트
        if "F12" in self.flags:
            units = self._f12(units, cands, question, c, log)  # 먼저 확신 있는 근거를 정하고
            stages["f12"] = [u.id for u in units]
        if "F10" in self.flags:
            units = self._f10(units, log)  # 그 안에서 중복·잔여를 정리한다
            stages["f10"] = [u.id for u in units]
        units = self._expand(units, question, c, log)
        stages["expand"] = [u.id for u in units]
        if "F13" in self.flags:
            v = verify_context(
                question,
                [
                    (u.chunk.applicable_models, u.chunk.model_tag_source, u.chunk.text)
                    for u in units
                ],
            )
            log["issues"] = v["issues"]
            vb = verify_context(
                question,
                [(u.chunk.applicable_models, u.chunk.model_tag_source, u.chunk.text) for u in base],
            )
            if (
                v["issues"] and not vb["issues"]
            ):  # 압축 때문에 생긴 문제 → 원본(기준) 컨텍스트로 fallback 하고 확장은 유지
                log["added"] = []
                units = self._expand(list(base), question, c, log)
                log["fallback"] = True
        stages["final"] = [u.id for u in units]
        return Result(units, log)
