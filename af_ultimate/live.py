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
    # F14(근거 보존, 옵트인): 같은 설정에 F14 만 추가하는 단일 변수 후보(EP1/EP3/EP5). 기본 팔은 F14 없음
    "EP1-LITE-F14": ({"F10", "F12", "F13", "F14"}, "lite"),
    "EP3-ACC-F14": ({"F08", "F09", "F10", "F11", "F12", "F13", "F14"}, "accuracy"),
    "EP5-BAL-F14": ({"F08", "F09", "F10", "F11", "F12", "F13", "F14"}, "balanced"),
    # U1(통합 후보): AF 조립 뒤에 #121 줄 단위 추출(context_select)을 적용 — 신규 임베딩 0, 실제 생성 정확도는 미측정(오프라인 3문항 회귀 → 보류 후보)
    "AF-U1-LITE-SEL": ({"F10", "F12", "F13"}, "lite"),
    "AF-U1-BAL-SEL": ({"F08", "F09", "F10", "F11", "F12", "F13"}, "balanced"),
    # V2 후보(무료 오프라인만 검증, 생성 정확도 미측정): AF-U1-LITE-SEL + F14(밀려난 검색 상위 근거 복원) + FST(구조·순서 질문에만 구성 단위)
    "V2-U1-LITE": ({"F10", "F12", "F13", "F14", "FST"}, "lite"),
    "V2-U1-LITE-Q": (
        {"F10", "F12", "F13", "F14", "F14Q", "FST"},
        "lite",
    ),  # + 질문 관련성 가드(문서 보장 슬롯 보호)
    # F14 제외 후보(B trace: QSG 개선 문항 다수의 정답 근거가 문서 보장 슬롯 8번째 자리로 도착 → F14 가 제거할 위험): 구조 단위(FST)만 추가
    "V2-U1-LITE-FST": ({"F10", "F12", "F13", "FST"}, "lite"),
    "V2-U1-LITE-RW0": (
        {"F10", "F12", "F13", "FST"},
        "lite",
    ),  # V2-U1-LITE-FST 와 조립 동일, 질문 재작성 추론 effort=none (REWRITE ablation)
}
V2_RW0 = {"V2-U1-LITE-RW0"}
# R 계열(최신 main #122 로컬 cross-encoder 통합, AF-07d 쪽 단위 색인 + AF 조립 + local_rerank). -RR: 재정렬 켬, -K5: 같은 구성에서 재정렬만 끈 대조
R_SPEC = {
    "R1-BAL-RR": ("AF-ULT-BAL", True),
    "R2-LITE-RR": ("AF-ULT-LITE", True),
    "R3-ACC-RR": ("AF-ULT-ACC", True),
    "R1-BAL-K5": ("AF-ULT-BAL", False),
    "R2-LITE-K5": ("AF-ULT-LITE", False),
    "R3-ACC-K5": ("AF-ULT-ACC", False),
}
for _n, (_b, _r) in R_SPEC.items():
    ULT[_n] = ULT[_b]
R_TOPK = {"R1-TOP8": 8, "R2-TOP10": 10}  # R0 와 같은 데이터·설정에서 Top K 만 변경(C0 계열)
R_ADAPT = {
    "R3-ADAPT-RR": dict(kmin=5, kmax=8, theta=0.6)
}  # AF-07d + 로컬 재정렬, Top8 에서 근거 충분 시 확장 중단(r_adaptive.choose_k)
ULT["R3-ADAPT-RR"] = (set(), "balanced")
LOCAL_RERANK_K5MX = {  # #122 xrr20_k5_mx 와 같은 값
    "enabled": True,
    "model": "BAAI/bge-reranker-v2-m3",
    "candidates": 20,
    "max_chars": 1200,
    "batch_size": 8,
    "device": "cpu",
    "max_length": 512,
    "search_weight": 0.3,
    "per_model": 1,
}


def r_overrides(cfg, rerank, k=5):
    """AF 기본 설정(v8·k8)을 제출 구성(k5_mx)의 생성·검색 값으로 맞춘다: 근거 5, v10, 질문 분해 추론 none, (선택) 로컬 재정렬. 데이터는 AF-07d 그대로."""
    cfg["top_k_final"] = k
    cfg["generation"]["prompt_version"] = "v10"
    cfg["generation"]["reasoning_effort_by_purpose"] = {"rewrite": "none"}
    if rerank:
        cfg["optimization"]["local_rerank"] = dict(LOCAL_RERANK_K5MX)
    return cfg


U1_SELECT = {
    "AF-U1-LITE-SEL": dict(max_chars=700, by_rank=(1500, 1200, 1000, 900), protect_steps=True),
    "AF-U1-BAL-SEL": dict(max_chars=700, by_rank=(1500, 1200, 1000, 900), protect_steps=True),
    **{
        n: dict(max_chars=700, by_rank=(1500, 1200, 1000, 900), protect_steps=True)
        for n in ("V2-U1-LITE", "V2-U1-LITE-FST", "V2-U1-LITE-Q", "V2-U1-LITE-RW0")
    },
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
    **{n: set() for n in R_TOPK},
    "R0-K5MX": set(),  # 최신 main 기준선(#122 xrr20_k5_mx): C0 데이터 + 로컬 재정렬, AF 기술 없음
    "C0-121": set(),
    "C2-121": {"dedupe", "F08"},
    "C1-121": set(),  # C0 + AF 표 사실 청크(2,707청크 색인, 신규 임베딩 72 완료)
    "C1C2-121": {"dedupe", "F08"},
}
ARM_DATA = {  # arm -> (chunks, index, cfg, sha)
    **{
        n: (
            C0_CHUNKS,
            C0_INDEX,
            REPO / "configs/experiments/B_hybrid_minmax_v10_sub400o3p_tf_xrr20_k5_mx.yaml",
            C0_SHA,
        )
        for n in R_TOPK
    },
    "R0-K5MX": (
        C0_CHUNKS,
        C0_INDEX,
        REPO / "configs/experiments/B_hybrid_minmax_v10_sub400o3p_tf_xrr20_k5_mx.yaml",
        C0_SHA,
    ),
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
    r_arm = next((a for a in arms_arg if a in R_SPEC or a in R_ADAPT), None)
    v2_rw0 = next((a for a in arms_arg if a in V2_RW0), None)
    if v2_rw0 and len(arms_arg) > 1:
        raise SystemExit("V2-U1-LITE-RW0 는 설정이 달라 팔 하나씩 실행한다")
    if (c0_arm or r_arm) and len(arms_arg) > 1:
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
            if c0_arm in R_TOPK:
                cfg["top_k_final"] = R_TOPK[c0_arm]
        if v2_rw0 and Path(path) == Path(AF.BASE):
            cfg["name"] = f"live_{v2_rw0}"
            cfg["generation"]["reasoning_effort_by_purpose"] = {
                "rewrite": "none"
            }  # 나머지 설정 동일, 재작성만 none
        if r_arm and Path(path) == Path(AF.BASE):
            cfg["name"] = f"live_{r_arm}"
            cfg = (
                r_overrides(cfg, True, 8)
                if r_arm in R_ADAPT
                else r_overrides(cfg, R_SPEC[r_arm][1])
            )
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
        cur["rr_order"] = None
        cur["adaptive"] = None
        want_rr = (
            cur["arm"] == "R0-K5MX"
            or cur["arm"] in R_TOPK
            or cur["arm"] in R_ADAPT
            or (cur["arm"] in R_SPEC and R_SPEC[cur["arm"]][1])
        )
        if (cur["arm"] in R_SPEC or want_rr) and want_rr != (self.local_reranker is not None):
            raise RerankAbort(
                f"[중단] {cur['arm']}: 리랭커 상태가 후보 정의와 다름(기대 {want_rr})"
            )
        r = orig_answer(self, question, deadline, trace)
        if trace is not None and (cur["arm"] in R_SPEC or want_rr):
            from af_ultimate import rr_status as RS

            # 실제 실행(ok)·정상 생략(후보 ≤ K, 후보 0)·미측정을 구분해 남긴다(실패는 위 RerankAbort 로 이미 중단)
            trace["af_rr_status"], trace["af_rr_skip_reason"] = RS.classify(
                trace, want_rr, int(self.cfg["top_k_final"])
            )
        if cur["units"] is not None:
            r, cmap = (
                finalize(r, cur["units"], c0_anchors, partial=True)
                if cur["arm"] in C0_ARMS
                else finalize(r, cur["units"], anchors)
            )
            if trace is not None:
                trace["af_ultimate_citation_map"] = cmap
                trace["af_ultimate_context"] = [u.chunk.chunk_id for u in cur["units"]]
                if cur.get("adaptive"):
                    trace["af_adaptive_k"] = cur["adaptive"] | {
                        "pipeline_context_count": len(trace.get("context") or []),
                        "final_context_count": len(cur["units"]),
                    }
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
        order = (
            cur.get("rr_order") or cur["ids"]
        )  # 로컬 재정렬이 켜져 있으면 재정렬 순서를 후보 순서로 사용
        cands = [rel.ev[i] for i in order if i in rel.ev and i not in have]
        res = Assembler(rel, flags, preset).assemble(
            question, models, list(chunks), cands, ranked_ids=order
        )
        if cur["arm"] in U1_SELECT:
            from af_ultimate.ctx121 import apply_select

            res.units = apply_select(
                res.units, cur.get("queries") or [question], **U1_SELECT[cur["arm"]]
            )
        if cur["arm"] in R_ADAPT:
            from af_ultimate.r_adaptive import choose_k

            a = R_ADAPT[cur["arm"]]
            k = choose_k(
                question,
                models,
                [u.chunk.text for u in res.units],
                a["kmin"],
                min(a["kmax"], len(res.units)),
                a["theta"],
            )
            cur[
                "adaptive"
            ] = {  # 설정값·선택값·실제 생성 근거 수를 따로 남긴다(trace.context 는 파이프라인의 자르기 전 근거)
                "configured_kmin": a["kmin"],
                "configured_kmax": a["kmax"],
                "theta": a["theta"],
                "assembled_units": len(res.units),
                "selected_k": k,
            }
            res.units = res.units[:k]
        cur["units"] = res.units
        return orig_gen(
            question, [u.chunk for u in res.units], models, deadline, client, prompt_version, **kw
        )

    from brag.retrieve import cross_rerank as CR

    orig_rr_cls = CR.CrossEncoderReranker
    if mock:  # 모델 미설치 환경: 가짜 재정렬기(효과 측정 아님)로 통합만 점검
        from af_ultimate.rerank_fake import FakeCrossEncoderReranker

        CR.CrossEncoderReranker = FakeCrossEncoderReranker
    rr_target = CR.CrossEncoderReranker

    class RerankAbort(BaseException):  # pipeline 의 except Exception 을 통과해 실행 전체를 멈춘다
        pass

    def rr_spy(self, question, chunks):
        try:
            out = _rr_orig(self, question, chunks)
        except Exception as e:  # 하이브리드 순위로 조용히 대체하지 않는다
            raise RerankAbort(f"[중단] 로컬 리랭커 실행 실패: {type(e).__name__}: {e}") from e
        cur["rr_order"] = [
            c.chunk_id for c in out
        ]  # 재정렬 순서(후보 전체)를 조립기 후보 순서로 전달
        return out

    _rr_orig = rr_target.rerank
    rr_target.rerank = rr_spy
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
        rr_target.rerank = _rr_orig
        CR.CrossEncoderReranker = orig_rr_cls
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
