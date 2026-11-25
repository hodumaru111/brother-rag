"""AF-ULTIMATE 후보를 기존 실제 생성 실행기(tools/af_generation_live.py)에 안전하게 추가하는 얇은 확장.
 - 기존 실행기의 비용 예약·호출 수 상한·usage 원장·중단 로직은 그대로 사용한다(복사·수정 없음).
 - 추가 후보(팔): AF-07d-HOOK(조립 없음, 기준 재현), AF-ULT-ACC, AF-ULT-BAL, AF-ULT-LITE — 모두 AF-07d 색인·검색 청크·생성 근거를 쓰므로 신규 임베딩 0.
 - 기본은 PLAN ONLY(API 호출 0). 실제 호출은 --approve-live + OPENAI_API_KEY 가 있을 때만(기존 실행기 규칙).
 - --mock: 가짜 chat + 캐시 replay(질의 임베딩·질문 분해)로 같은 실행기를 API 없이 끝까지 돌려 연결을 검증한다(결과는 mock, 정확도 아님).
사용: python -m af_ultimate.live --eval dev40 --arms AF-07d AF-ULT-BAL --max-usd 0.2 [--approve-live] [--mock]"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORK = Path(
    __import__("os").environ.get("AF_WORK") or REPO / ".cache" / "b2-chunk-optimization"
)  # 개발 사본: 읽기 전용 AF 캐시 위치 지정
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(WORK / "tools"))
ULT = {
    "AF-07d-HOOK": (set(), "balanced"),
    "AF-ULT-ACC": ({"F08", "F09", "F10", "F11", "F12", "F13"}, "accuracy"),
    "AF-ULT-BAL": ({"F08", "F09", "F10", "F11", "F12", "F13"}, "balanced"),
    "AF-ULT-LITE": ({"F10", "F12", "F13"}, "lite"),
    # U1(통합 후보): AF 조립 뒤에 #121 줄 단위 추출(context_select)을 적용 — 신규 임베딩 0, 실제 생성 정확도는 미측정(오프라인 3문항 회귀 → 보류 후보)
    "AF-U1-LITE-SEL": ({"F10", "F12", "F13"}, "lite"),
    "AF-U1-BAL-SEL": ({"F08", "F09", "F10", "F11", "F12", "F13"}, "balanced"),
}
U1_SELECT = {
    "AF-U1-LITE-SEL": dict(max_chars=700, by_rank=(1500, 1200, 1000, 900), protect_steps=True),
    "AF-U1-BAL-SEL": dict(max_chars=700, by_rank=(1500, 1200, 1000, 900), protect_steps=True),
}


C0_SHA = "8c7ddcbae8a1aa1e3b3875efb142982fcd7b6236c0735ba08b15d3851e7e88fc"
C0_CHUNKS = REPO / "data/processed/chunks_sub400o3p_tf.jsonl"
C0_INDEX = REPO / "data/index.sub400o3ptf"
C0_CFG = REPO / "configs/experiments/B_hybrid_minmax_rerank_v10_sub400o3p_tf_k9.yaml"
# C0 계열 팔(#121 소스·운영 구성 6b4fa98 설정 그대로 + 선택적 AF 컨텍스트 기술). 신규 임베딩 0(기존 C0 색인).
C1_SHA = "2a77ee1317632190869de615497ac4af4c985e8887071478995e3513fc7399d6"
C1_CHUNKS = REPO / "data/processed/chunks_c1.jsonl"
C1_INDEX = REPO / "data/index.c1"
C1_CFG = REPO / "configs/experiments/AF_C1_aftf.yaml"
C0_ARMS = {
    "C0-121": set(),
    "C2-121": {"dedupe", "F08"},
    "C1-121": set(),  # C0 + AF 표 사실 청크(2,707청크 색인, 신규 임베딩 72 완료)
    "C1C2-121": {"dedupe", "F08"},
}
ARM_DATA = {  # arm -> (chunks, index, cfg, sha)
    "C0-121": (C0_CHUNKS, C0_INDEX, C0_CFG, C0_SHA),
    "C2-121": (C0_CHUNKS, C0_INDEX, C0_CFG, C0_SHA),
    "C1-121": (C1_CHUNKS, C1_INDEX, C1_CFG, C1_SHA),
    "C1C2-121": (C1_CHUNKS, C1_INDEX, C1_CFG, C1_SHA),
}


def main():
    mock = "--mock" in sys.argv
    if mock:
        sys.argv.remove("--mock")
        os.environ.setdefault("OPENAI_API_KEY", "offline-dummy-credential")
    import af_generation_eval as AF
    import af_generation_live as LIVE

    import brag.pipeline as PL
    from af_ultimate.assembler import Assembler
    from af_ultimate.citation import AnchorIndex, finalize
    from af_ultimate.relidx import RelIndex

    for n in ULT:
        AF.ARMS[n] = AF.ARMS["AF-07d"]
    for n in C0_ARMS:
        AF.ARMS[n] = (ARM_DATA[n][0], ARM_DATA[n][1], "C")

    from brag.generate.store import ChunkStore

    def _validate(name):
        if name in C0_ARMS:
            assert (
                hashlib.sha256(ARM_DATA[name][0].read_bytes()).hexdigest() == ARM_DATA[name][3]
            ), "C0 청크 SHA 불일치"
            return ChunkStore.from_jsonl(ARM_DATA[name][0])
        return orig_validate("AF-07d" if name in ULT else name)

    orig_validate = AF.validate_arm
    orig_create = None
    AF.validate_arm = _validate
    arms_arg = []
    if "--arms" in sys.argv:
        for x in sys.argv[sys.argv.index("--arms") + 1 :]:
            if x.startswith("--"):
                break
            arms_arg.append(x)
    c0_arm = next((a for a in arms_arg if a in C0_ARMS), None)
    if c0_arm and len(arms_arg) > 1:
        raise SystemExit(
            "C0 계열 팔은 팔 하나씩 실행한다(설정·소스가 다름; live_run 이 자동으로 나눠 호출)"
        )
    orig_lc = LIVE.load_config

    def _lc_override(path):
        cfg = orig_lc(path)
        if c0_arm and Path(path) == Path(
            AF.BASE
        ):  # C0 팔: 운영 구성(6b4fa98 설정 체인 전체)을 그대로 사용
            cfg = orig_lc(ARM_DATA[c0_arm][2])
            cfg["name"] = f"live_{c0_arm}"
            cfg["data"]["chunks"] = str(ARM_DATA[c0_arm][0])
            cfg["data"]["index_dir"] = str(ARM_DATA[c0_arm][1])
            cfg["pricing"] = orig_lc(AF.BASE)["pricing"]  # 같은 단가표(비교 조건)
        return cfg

    LIVE.load_config = _lc_override
    rel = RelIndex(WORK, REPO)
    cur = {"arm": None, "ids": []}
    orig_answer, orig_sq, orig_gen = (
        PL.RagPipeline.answer,
        PL.RagPipeline._search_queries,
        PL.generate_answer,
    )
    anchors = AnchorIndex(rel.ev)
    c0_store = ChunkStore.from_jsonl(ARM_DATA[c0_arm][0]) if c0_arm else None
    c0_anchors = AnchorIndex(c0_store._by_id) if c0_arm else None

    def answer(self, question, deadline, trace=None):
        cur["arm"] = self.cfg["name"].replace("live_", "", 1)
        cur["units"] = None
        r = orig_answer(self, question, deadline, trace)
        if cur["units"] is not None:
            r, cmap = (
                finalize(r, cur["units"], c0_anchors, partial=True)
                if cur["arm"] in C0_ARMS
                else finalize(r, cur["units"], anchors)
            )
            if trace is not None:
                trace["af_ultimate_citation_map"] = cmap
                trace["af_ultimate_context"] = [u.chunk.chunk_id for u in cur["units"]]
        return r

    def sq(self, queries, models):
        r = orig_sq(self, queries, models)
        final = r.get(self.stage) or []
        cur["ids"] = [h.chunk_id for h in sorted(final, key=lambda h: h.rank)]
        cur["queries"] = list(queries)
        return r

    def gen(question, chunks, models, deadline, client, prompt_version, **kw):
        if cur["arm"] in C0_ARMS:
            flags = C0_ARMS[cur["arm"]]
            if not flags:
                return orig_gen(question, chunks, models, deadline, client, prompt_version, **kw)
            from af_ultimate.assembler import Unit
            from af_ultimate.c1c2 import dedupe_overlap, f08_units

            units = [Unit(chunk=c) for c in chunks]
            if "dedupe" in flags:
                units = dedupe_overlap(units)
            if "F08" in flags:
                units, _ = f08_units(rel, units, question, models)
            cur["units"] = units
            return orig_gen(
                question, [u.chunk for u in units], models, deadline, client, prompt_version, **kw
            )
        if cur["arm"] not in ULT or cur["arm"] == "AF-07d-HOOK" and False:
            return orig_gen(question, chunks, models, deadline, client, prompt_version, **kw)
        flags, preset = ULT[cur["arm"]]
        have = {c.chunk_id for c in chunks}
        cands = [rel.ev[i] for i in cur["ids"] if i in rel.ev and i not in have]
        res = Assembler(rel, flags, preset).assemble(question, models, list(chunks), cands)
        if cur["arm"] in U1_SELECT:
            from af_ultimate.ctx121 import apply_select

            res.units = apply_select(
                res.units, cur.get("queries") or [question], **U1_SELECT[cur["arm"]]
            )
        cur["units"] = res.units
        return orig_gen(
            question, [u.chunk for u in res.units], models, deadline, client, prompt_version, **kw
        )

    PL.RagPipeline.answer = answer
    PL.RagPipeline._search_queries = sq
    PL.generate_answer = gen
    if mock:
        import openai.resources.chat.completions as C

        from af_ultimate import capture as CP
        from af_ultimate.capture import fake_chat_impl

        CP.install_replay(
            lenient=True
        )  # 질의 임베딩·질문 분해 replay(없으면 예외), chat 은 아래 가짜로 교체
        orig_create = C.Completions.create
        C.Completions.create = fake_chat_impl()
    try:
        LIVE.main()
    finally:
        LIVE.load_config = orig_lc
        PL.RagPipeline.answer, PL.RagPipeline._search_queries, PL.generate_answer = (
            orig_answer,
            orig_sq,
            orig_gen,
        )
        AF.validate_arm = orig_validate  # 반복 호출(live_run)에서 패치가 겹치지 않게 복구
        if orig_create is not None:
            C.Completions.create = orig_create
        outs = sorted(
            (AF.ROOT / "af_generation").glob("live-*")
        )  # 실행기와 같은 출력 루트(live_run 의 mock 분리 지원)

        if outs and "--approve-live" in sys.argv:
            meta = {
                "af_ultimate_arms": {
                    n: {"flags": sorted(f), "preset": p} for n, (f, p) in ULT.items()
                },
                "mock": mock,
                "code_sha256": {
                    f.name: hashlib.sha256(f.read_bytes()).hexdigest()[:16]
                    for f in sorted((REPO / "af_ultimate").glob("*.py"))
                },
                "note": "기존 실행기 manifest.json 과 함께 보관. 조립기는 질문 문장·검색 결과만 사용(Gold 미사용).",
            }
            (outs[-1] / "ultimate_manifest.json").write_text(
                json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8"
            )


if __name__ == "__main__":
    main()
