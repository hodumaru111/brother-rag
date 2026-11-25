"""표·각주 쪽 간 연결 sidecar 테스트. 합성 청크로 정상·실패 사례를 확인하고, 실제 청크가 있으면 커밋된 sidecar 도 검증한다."""

import copy
import json
import os
from pathlib import Path

import pytest

from brag.ingest import footnote_links as fl

DOC = "docx_ko"


def chunk(page: int, text: str, doc: str = DOC) -> dict:
    return {
        "chunk_id": f"{doc}:p{page:04d}:0001",
        "document_id": doc,
        "page_start": page,
        "page_end": page,
        "text": text,
    }


SRC_TEXT = "사양 표 용지 크기 2 A4 최대 용지 용량 3 최대 80매\n다른 행 5 값"
TGT_TEXT = "표 계속\n2 광택지 권장 안내입니다.\n3 DCP-T830DW/MFC-T930DW만 한 번에 1매만 넣을 수 있습니다.\n4 다른 각주입니다."


@pytest.fixture
def chunks() -> dict:
    cs = [
        chunk(10, SRC_TEXT),
        chunk(11, TGT_TEXT),
        chunk(12, "다른 쪽"),
        chunk(30, "먼 쪽 1 가나다 2 라마바"),
        chunk(10, "다른 문서", doc="other_ko"),
    ]
    return {c["chunk_id"]: c for c in cs}


def good(chunks: dict, **over) -> dict:
    args = {
        "document_id": DOC,
        "relation_type": "footnote_body",
        "source_page": 10,
        "source_anchor": "최대 용지 용량 3 최대 80매",
        "target_page": 11,
        "target_anchor": "3 DCP-T830DW/MFC-T930DW만 한 번에 1매만",
        "marker": "3",
        "status": "TEXT_VERIFIED",
    }
    args.update(over)
    return fl.make_link(chunks, **args)


def write_meta(cp: Path, lp: Path, chunks: dict) -> Path:
    mp = fl.default_meta_path(lp)
    meta = fl.build_meta(cp, lp, len(chunks), len(fl.load_links(lp)))
    mp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return mp


def codes(links, chunks, pdf=None, level="error") -> set[str]:
    return {p.code for p in fl.validate_links(links, chunks, pdf) if p.level == level}


# ── 정상 ──
def test_valid_link_passes_and_derives_models(chunks):
    link = good(chunks)
    assert codes([link], chunks) == set()
    assert link["footnote_models"] == [
        "DCP-T830DW",
        "MFC-T930DW",
    ]  # 각주 문장에 있는 모델만(확장 없음)
    assert (
        link["source_chunk_id"] == f"{DOC}:p0010:0001"
        and link["target_chunk_id"] == f"{DOC}:p0011:0001"
    )


def test_footnote_window_stops_at_next_footnote_and_sentence():
    t = fl.norm(TGT_TEXT)
    start = t.index("3 DCP")
    w = fl.footnote_window(t, start, "3")
    assert w.endswith("넣을 수 있습니다.") and "4 다른" not in w


def test_table_continuation_link_without_marker(chunks):
    link = good(
        chunks,
        relation_type="table_continuation",
        marker=None,
        source_anchor="최대 용지 용량 3 최대 80매",
        target_anchor="2 광택지 권장 안내입니다.",
        target_end_anchor="3 DCP-T830DW/MFC-T930DW만",
    )
    assert codes([link], chunks) == set()
    assert link["direction"] == "bidirectional"


def test_pdf_crosscheck_ok_and_mismatch(chunks):
    link = good(chunks)
    ok = {(DOC, 10): SRC_TEXT, (DOC, 11): TGT_TEXT}
    assert codes([link], chunks, ok) == set()
    changed = {
        (DOC, 10): SRC_TEXT,
        (DOC, 11): TGT_TEXT.replace("있습니다", "없습니다"),
    }  # 원본 PDF 문구 변경
    assert {"E_PDF_BODY"} <= codes([link], chunks, changed)
    missing_anchor = {(DOC, 10): SRC_TEXT, (DOC, 11): "전혀 다른 텍스트"}
    assert "E_PDF_TARGET" in codes([link], chunks, missing_anchor)


def test_links_by_source_excludes_review_required(chunks):
    a, b = (
        good(chunks),
        good(
            chunks,
            marker="2",
            source_anchor="용지 크기 2 A4",
            target_anchor="2 광택지 권장 안내입니다.",
            status="REVIEW_REQUIRED",
        ),
    )
    usable = fl.links_by_source([a, b])
    assert [x["footnote_marker"] for x in usable[a["source_chunk_id"]]] == ["3"]


def test_validation_does_not_mutate_chunks_or_links(chunks):
    link = good(chunks)
    before_c, before_l = copy.deepcopy(chunks), copy.deepcopy(link)
    fl.validate_links([link], chunks)
    assert chunks == before_c and link == before_l


def test_cli_leaves_chunk_file_unchanged(tmp_path, chunks, capsys):
    cp, lp = tmp_path / "chunks.jsonl", tmp_path / "links.jsonl"
    cp.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in chunks.values()), encoding="utf-8"
    )
    fl.write_links(lp, [good(chunks)])
    write_meta(cp, lp, chunks)
    sha = fl.sha256_file(cp)
    assert fl.main(["--chunks", str(cp), "--links", str(lp), "--expect-chunks-sha", sha[:8]]) == 0
    assert fl.sha256_file(cp) == sha and '"chunks_unchanged": true' in capsys.readouterr().out
    assert (
        fl.main(["--chunks", str(cp), "--links", str(lp), "--expect-chunks-sha", "deadbeef"]) == 2
    )


# ── make_link 가 앵커 문제를 즉시 거부 ──
@pytest.mark.parametrize(
    "over",
    [
        {"source_anchor": "없는 구절 입니다 여기"},
        {"target_anchor": "3 존재하지 않는 각주 문장"},
        {"source_anchor": "2"},
    ],
)
def test_make_link_rejects_missing_or_ambiguous_anchor(chunks, over):
    chunks[f"{DOC}:p0010:0001"]["text"] += " 2 2"  # '2' 가 여러 번 나오게
    with pytest.raises(ValueError):
        good(chunks, **over)


# ── 실패 사례: 검출 코드 ──
def mutate(link: dict, **kw) -> dict:
    x = dict(link)
    x.update(kw)
    return x


def test_missing_source_and_target_chunk(chunks):
    link = good(chunks)
    assert "E_SOURCE_MISSING" in codes(
        [mutate(link, source_chunk_id=f"{DOC}:p0099:0001", source_page=99)], chunks
    )
    assert "E_TARGET_MISSING" in codes(
        [mutate(link, target_chunk_id=f"{DOC}:p0098:0001", target_page=98)], chunks
    )


def test_cross_document_link_detected(chunks):
    link = good(chunks)
    assert "E_DOC_MISMATCH" in codes(
        [mutate(link, target_chunk_id="other_ko:p0010:0001", target_page=10)], chunks
    )


def test_page_mismatch_direction_and_self_reference(chunks):
    link = good(chunks)
    assert "E_PAGE_MISMATCH" in codes([mutate(link, target_page=12)], chunks)
    assert "E_DIRECTION" in codes(
        [
            mutate(
                link,
                source_chunk_id=link["target_chunk_id"],
                source_page=11,
                target_chunk_id=f"{DOC}:p0010:0001",
                target_page=10,
            )
        ],
        chunks,
    )
    far = mutate(link, target_chunk_id=f"{DOC}:p0030:0001", target_page=30)
    assert "E_DIRECTION" in codes([far], chunks)
    assert "E_SELF_REF" in codes(
        [mutate(link, target_chunk_id=link["source_chunk_id"], target_page=10)], chunks
    )


def test_duplicate_id_and_duplicate_link(chunks):
    link = good(chunks)
    assert {"E_DUP_ID", "E_DUP_LINK"} <= codes([link, copy.deepcopy(link)], chunks)


def test_anchor_missing_ambiguous_and_marker_errors(chunks):
    link = good(chunks)
    assert "E_ANCHOR_SOURCE" in codes(
        [mutate(link, source_anchor="존재하지 않는 구절입니다")], chunks
    )
    assert "E_ANCHOR_TARGET" in codes(
        [mutate(link, target_anchor="3 존재하지 않는 각주 문장")], chunks
    )
    assert "E_MARKER_SOURCE" in codes(
        [mutate(link, footnote_marker="4")], chunks
    )  # source 앵커에 번호 4 가 없음
    assert "E_MARKER_TARGET" in codes(
        [mutate(link, footnote_marker="2", source_anchor="용지 크기 2 A4")], chunks
    )  # target 앵커는 '3 ' 으로 시작
    assert "E_ANCHOR_LEN" in codes([mutate(link, source_anchor="2 A4")], chunks)


def test_changed_chunk_text_breaks_body_hash_and_models(chunks):
    link = good(chunks)
    chunks[link["target_chunk_id"]]["text"] = TGT_TEXT.replace(
        "있습니다", "없습니다"
    )  # 각주 본문이 바뀜(앵커 밖)
    assert "E_BODY_HASH" in codes([link], chunks)
    chunks[link["target_chunk_id"]]["text"] = TGT_TEXT
    wrong_models = mutate(
        link, footnote_models=["DCP-T830DW", "MFC-T930DW", "MFC-L2805DW"]
    )  # 임의 확장
    assert "E_MODELS" in codes([wrong_models], chunks)


def test_marker_collision_between_tables_is_flagged(chunks):
    # 같은 쪽에 번호 3 정의가 두 번 → 앵커로만 구분되며, 설명 없는 VERIFIED 는 거부
    chunks[f"{DOC}:p0011:0001"]["text"] = (
        TGT_TEXT + "\n1 첫 각주입니다. 3 다른 표의 각주 문장입니다."
    )
    link = good(chunks, status="VERIFIED")
    cs = codes([link], chunks)
    assert "E_COLLISION_UNEXPLAINED" in cs
    explained = good(chunks, status="VERIFIED", scope_note="용지 입력 표 최대 용지 용량 행")
    assert "E_COLLISION_UNEXPLAINED" not in codes([explained], chunks)
    assert "W_MARKER_COLLISION" in codes([explained], chunks, level="warning")


def test_schema_and_status_errors(chunks):
    link = good(chunks)
    broken = {k: v for k, v in link.items() if k != "target_body_sha256"}
    assert "E_SCHEMA" in codes([broken], chunks)
    assert "E_STATUS" in codes([mutate(link, status="DONE")], chunks)
    assert "E_SCHEMA" in codes([mutate(link, relation_type="magic")], chunks)


def test_detect_candidates_is_review_only_and_conservative():
    cs = {
        c["chunk_id"]: c
        for c in [
            chunk(10, "용량 3 80매 값 4 80매"),
            chunk(11, "계속\n3 첫 각주 문장입니다.\n4 둘째 각주 문장입니다."),
        ]
    }
    found = fl.detect_candidates(cs)
    assert found and all(
        c["status"] == "REVIEW_REQUIRED" and c["method"] == "heuristic_adjacent_page" for c in found
    )
    assert {c["footnote_marker"] for c in found} == {"3", "4"}
    # 원래 쪽에 같은 번호 정의가 있으면(번호 충돌) 자동으로 연결하지 않는다
    own = {
        c["chunk_id"]: c
        for c in [
            chunk(10, "용량 3 값\n3 자체 각주입니다.\n4 둘째 자체 각주입니다."),
            chunk(11, "계속\n3 첫 각주 문장입니다.\n4 둘째 각주 문장입니다."),
        ]
    }
    assert fl.detect_candidates(own) == []


# ── 실제 데이터(있을 때만): 커밋된 sidecar 가 실제 운영 청크와 맞는지 ──
REAL_CHUNKS = os.environ.get("BRAG_CHUNKS", "data/processed/chunks.jsonl")
REAL_LINKS = Path(__file__).resolve().parent.parent / "data" / "footnote_links.jsonl"


@pytest.mark.skipif(
    not Path(REAL_CHUNKS).exists() or not REAL_LINKS.exists(),
    reason="실제 청크 파일 없음(커밋 금지 데이터)",
)
def test_committed_sidecar_matches_real_chunks():
    chunks, links = fl.load_chunks(REAL_CHUNKS), fl.load_links(REAL_LINKS)
    before = fl.sha256_file(REAL_CHUNKS)
    assert [p for p in fl.validate_links(links, chunks) if p.level == "error"] == []
    assert fl.load_links_checked(REAL_LINKS, REAL_CHUNKS)  # 기준 chunks_sha256 일치
    assert fl.sha256_file(REAL_CHUNKS) == before and len(links) >= 1
    assert all(link["status"] in fl.STATUSES for link in links)
    assert {link["target_chunk_id"] for link in links} <= set(chunks)


# ── 신규: table_continuation 양방향, 모델 그룹별 각주, 청크 SHA 안전장치 ──
def tbl(chunks: dict, **over) -> dict:
    args = {
        "relation_type": "table_continuation",
        "marker": None,
        "source_anchor": "최대 용지 용량 3 최대 80매",
        "target_anchor": "2 광택지 권장 안내입니다.",
        "target_end_anchor": "3 DCP-T830DW/MFC-T930DW만",
    }
    args.update(over)
    return good(chunks, **args)


def test_table_continuation_is_bidirectional_and_footnote_body_is_not(chunks):
    t, f = tbl(chunks), good(chunks)
    assert t["direction"] == "bidirectional" and f["direction"] == "forward"
    # source 가 검색되면 target 구간, target 이 검색되면 source 구간(쪽 전체가 아니라 앵커 이후만)
    fwd, rev = fl.attachment(t, chunks, "source"), fl.attachment(t, chunks, "target")
    assert (
        fwd["chunk_id"] == t["target_chunk_id"]
        and fwd["text"].startswith("2 광택지")
        and "3 DCP" not in fwd["text"]
    )
    assert (
        rev["chunk_id"] == t["source_chunk_id"]
        and rev["text"].startswith("최대 용지 용량 3")
        and "사양 표" not in rev["text"]
    )
    assert len(rev["text"]) < len(fl.norm(SRC_TEXT))
    # footnote_body 는 역방향이 없다(불필요한 양방향화 금지)
    assert fl.attachment(f, chunks, "target") is None
    assert [x["link_id"] for xs in fl.links_by_target([t, f]).values() for x in xs] == [
        t["link_id"]
    ]


def test_direction_must_match_relation_type(chunks):
    t, f = tbl(chunks), good(chunks)
    assert "E_DIRECTION_TYPE" in codes([{**t, "direction": "forward"}], chunks)
    assert "E_DIRECTION_TYPE" in codes([{**f, "direction": "bidirectional"}], chunks)


def test_table_span_must_not_become_whole_page(chunks):
    # source_anchor 가 청크 맨 앞이면 구간이 쪽 전체에 가까워져 거부된다
    big = tbl(chunks, source_anchor="사양 표 용지 크기 2 A4 최대 용지 용량 3 최대 80매")
    assert "E_SPAN_TOO_LARGE" in codes([big], chunks)


def test_table_span_hash_detects_changed_source_chunk(chunks):
    t = tbl(chunks)
    chunks[t["source_chunk_id"]]["text"] = SRC_TEXT.replace("다른 행 5 값", "다른 행 6 값")
    assert "E_SPAN_HASH" in codes([t], chunks)


GROUP_TGT = "표 계속\n3 (DCP-T530DW/DCP-T535DW) 단면 인쇄 조건입니다. (DCP-T730DW/DCP-T830DW/MFC-T930DW) ADF 단면 인쇄 조건입니다.\n4 다음 각주입니다."


def test_model_group_footnote_keeps_every_group_and_exposes_parts():
    cs = {c["chunk_id"]: c for c in [chunk(10, "복사 3: 약 16W"), chunk(11, GROUP_TGT)]}
    link = fl.make_link(
        cs,
        document_id=DOC,
        relation_type="footnote_body",
        source_page=10,
        source_anchor="복사 3: 약 16W",
        target_page=11,
        target_anchor="3 (DCP-T530DW/DCP-T535DW) 단면 인쇄",
        marker="3",
        status="TEXT_VERIFIED",
    )
    # 첫 문장에서 자르면 두 번째 그룹(T730/T830/MFC-T930) 조건이 사라진다 → 다음 각주 번호 전까지 전체를 연결
    assert link["footnote_models"] == [
        "DCP-T530DW",
        "DCP-T535DW",
        "DCP-T730DW",
        "DCP-T830DW",
        "MFC-T930DW",
    ]
    assert [p["models"] for p in link["body_parts"]] == [
        ["DCP-T530DW", "DCP-T535DW"],
        ["DCP-T730DW", "DCP-T830DW", "MFC-T930DW"],
    ]
    assert fl.attachment(link, cs, "source")["text"].endswith("ADF 단면 인쇄 조건입니다.")
    assert codes([link], cs) == set()
    # body_parts 를 조작하면 검출
    assert "E_PARTS" in codes([{**link, "body_parts": []}], cs)


def test_footnote_window_never_truncates_silently(chunks):
    t = fl.norm("계속\n3 마지막 각주 문장입니다. 다음 절 제목")  # 다음 번호도 끝 앵커도 없음
    with pytest.raises(ValueError):
        fl.footnote_window(t, t.index("3 마지막"), "3")
    assert fl.footnote_window(t, t.index("3 마지막"), "3", "다음 절").endswith("입니다.")
    chunks[f"{DOC}:p0011:0001"]["text"] = TGT_TEXT.replace("4 다른 각주입니다.", "다음 절 제목")
    link = good(chunks, target_end_anchor="다음 절 제목")
    assert codes([link], chunks) == set()
    assert "E_WINDOW" in codes([{**link, "target_end_anchor": None}], chunks)  # 끝 앵커 없이는 거부
    too_long = fl.norm("3 " + "가" * 450 + " 4 다음")
    with pytest.raises(ValueError):
        fl.footnote_window(too_long, 0, "3")


def test_meta_blocks_chunks_sha_mismatch(tmp_path, chunks, capsys):
    cp, lp = tmp_path / "chunks.jsonl", tmp_path / "links.jsonl"
    cp.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in chunks.values()), encoding="utf-8"
    )
    fl.write_links(lp, [good(chunks)])
    mp = write_meta(cp, lp, chunks)
    assert fl.load_links_checked(lp, cp)  # 일치하면 로드
    assert fl.main(["--chunks", str(cp), "--links", str(lp)]) == 0
    # 청크 파일이 바뀌면(예: #91 적용, Trial v3 replace) 로더와 CLI 가 거부한다
    cp.write_text(
        cp.read_text(encoding="utf-8") + "\n" + json.dumps(chunk(99, "새 쪽"), ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(fl.SidecarMismatch, match="E_CHUNKS_SHA"):
        fl.load_links_checked(lp, cp)
    assert fl.main(["--chunks", str(cp), "--links", str(lp)]) == 2
    assert "E_CHUNKS_SHA" in capsys.readouterr().out
    # meta 없이 사용 불가, sidecar 만 수정돼도 거부
    mp.unlink()
    with pytest.raises(fl.SidecarMismatch, match="meta"):
        fl.load_links_checked(lp, cp)
    assert fl.main(["--chunks", str(cp), "--links", str(lp)]) == 2


def test_meta_detects_links_file_tampering(tmp_path, chunks):
    cp, lp = tmp_path / "chunks.jsonl", tmp_path / "links.jsonl"
    cp.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in chunks.values()), encoding="utf-8"
    )
    fl.write_links(lp, [good(chunks)])
    write_meta(cp, lp, chunks)
    fl.write_links(
        lp,
        [
            good(chunks),
            good(
                chunks,
                marker="2",
                source_anchor="용지 크기 2 A4",
                target_anchor="2 광택지 권장 안내입니다.",
            ),
        ],
    )
    with pytest.raises(fl.SidecarMismatch, match="E_LINKS_SHA|E_LINK_COUNT"):
        fl.load_links_checked(lp, cp)


def test_links_sha_ignores_crlf_checkout(tmp_path, chunks):
    cp, lp = tmp_path / "chunks.jsonl", tmp_path / "links.jsonl"
    cp.write_text(
        "\n".join(json.dumps(c, ensure_ascii=False) for c in chunks.values()), encoding="utf-8"
    )
    fl.write_links(lp, [good(chunks)])
    write_meta(cp, lp, chunks)
    lp.write_bytes(lp.read_bytes().replace(b"\n", b"\r\n"))  # Windows autocrlf 체크아웃 모사
    assert fl.load_links_checked(lp, cp)


# ── attachment(raw=True): 원문 줄바꿈 보존 ──
def _all_attachments(chunks, link):
    out = {}
    for side in ("source", "target"):
        out[side] = (fl.attachment(link, chunks, side), fl.attachment(link, chunks, side, raw=True))
    return out


def test_attachment_default_unchanged_and_raw_keeps_line_breaks(chunks):
    t = tbl(chunks)
    for side, (plain, raw) in _all_attachments(chunks, t).items():
        assert plain == fl.attachment(t, chunks, side)  # 기본 호출은 그대로(정규화 텍스트)
        assert "\n" not in plain["text"]
        assert (raw["chunk_id"], raw["page"]) == (plain["chunk_id"], plain["page"])
        assert fl.norm(raw["text"]) == plain["text"]  # 정규화하면 같은 구간
    # target(source 검색 시)은 원문 줄바꿈 유지, 앞뒤 공백·다음 각주는 포함하지 않음
    raw_t = fl.attachment(t, chunks, "source", raw=True)["text"]
    assert raw_t == "2 광택지 권장 안내입니다."
    raw_s = fl.attachment(t, chunks, "target", raw=True)["text"]
    assert raw_s == "최대 용지 용량 3 최대 80매\n다른 행 5 값"[: len(raw_s)] and "\n" in raw_s


def test_attachment_raw_preserves_footnote_body_and_end_anchor(chunks):
    cs = dict(chunks)
    body = "표 계속\n2 첫 문장입니다.\n  다음 줄\tDCP-T830DW만 가능합니다.\r\n3 다른 각주"
    cs["docx_ko:p0011:0001"] = chunk(11, body)
    f = good(cs, target_anchor="2 첫 문장입니다.", marker="2", target_end_anchor="3 다른 각주")
    assert (
        fl.attachment(f, cs, "source")["text"]
        == "2 첫 문장입니다. 다음 줄 DCP-T830DW만 가능합니다."
    )
    raw = fl.attachment(f, cs, "source", raw=True)["text"]
    assert raw == "2 첫 문장입니다.\n  다음 줄\tDCP-T830DW만 가능합니다."
    assert fl.model_codes(raw) == f["footnote_models"]  # 모델 그룹 보존
    assert fl.attachment(f, cs, "target", raw=True) is None


def test_attachment_raw_crlf_and_tabs(chunks):
    cs = dict(chunks)
    for nl in ("\n", "\r\n"):
        cs["docx_ko:p0011:0001"] = chunk(
            11, nl.join(["표 계속", "2\t광택지 안내", "3 DCP-T830DW/MFC-T930DW만", "4 끝"])
        )
        t = tbl(cs, target_anchor="2 광택지 안내", target_end_anchor="3 DCP-T830DW/MFC-T930DW만")
        assert fl.attachment(t, cs, "source", raw=True)["text"] == "2\t광택지 안내"
        assert (
            fl.norm(fl.attachment(t, cs, "source", raw=True)["text"])
            == fl.attachment(t, cs, "source")["text"]
        )


def test_attachment_raw_table_tail_keeps_internal_line_breaks(chunks):
    cs = dict(chunks)
    cs["docx_ko:p0011:0001"] = chunk(11, "표 계속\n2 가 행\n  3 나 행\n4 다 행 12")
    t = tbl(cs, target_anchor="2 가 행", target_end_anchor=None)
    plain = fl.attachment(t, cs, "source")["text"]
    raw = fl.attachment(t, cs, "source", raw=True)["text"]
    assert plain == "2 가 행 3 나 행 4 다 행"  # 쪽 번호 꼬리 제외(기존 동작)
    assert raw == "2 가 행\n  3 나 행\n4 다 행"
    assert fl.norm(raw) == plain


def test_raw_span_rejects_mismatch_instead_of_guessing():
    with pytest.raises(ValueError):
        fl.raw_span("가 나\n다", 0, 3, "다른 값")
    with pytest.raises(ValueError):
        fl.raw_span("가 나\n다", 0, 99, "가 나 다")
    assert fl.raw_span("가  나\n다", 0, 5, "가 나 다") == "가  나\n다"


def test_norm_with_index_matches_norm_and_positions():
    raw = " 가\t나\r\n\r\n다  라 "
    n, idx = fl.norm_with_index(raw)
    assert n == fl.norm(raw) == "가 나 다 라" and len(idx) == len(n)
    assert [raw[i] for i, ch in zip(idx, n, strict=True) if ch != " "] == [c for c in n if c != " "]
