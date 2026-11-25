"""큐레이션한 쪽 간 표·각주 연결을 청크와 대조해 `data/footnote_links.jsonl` 로 만든다(오프라인, 읽기 전용 입력).

입력은 쪽 번호·각주 번호·원문 구절뿐이다(질문·Gold·qid 없음). 앵커가 청크에서 정확히 한 번 나타나지 않으면 실패한다.
status 는 사람이 확인한 범위만 올린다:
  VERIFIED        원문 텍스트 앵커 + 원본 PDF 쪽 렌더 시각 대조(`evidence.render_checked`)
  TEXT_VERIFIED   원문 텍스트 앵커·지문 일치(렌더 대조는 아직 안 함)
  REVIEW_REQUIRED 번호 충돌·의미 연결 미확정
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from brag.ingest.footnote_links import (  # noqa: E402
    build_meta,
    default_meta_path,
    load_chunks,
    make_link,
    validate_links,
    write_links,
)

AUDIT = "CROSS_PAGE_FOOTNOTE_AUDIT.md"
# (case, doc, src_page, src_anchor, tgt_page, tgt_anchor, marker, relation, status, scope_note, review_notes)
SPECS: list[tuple] = [
    # ── inkjet_ko 일반 사양(p456·p458) ↔ 각주(p459) ── 감사 I-1
    (
        "I-1",
        "inkjet_ko",
        456,
        "50/60Hz 소비 전력 2 • DCP-T530DW",
        459,
        "2 제품을 USB 인터페이스에 연결한 상태로 측정한 것입니다.",
        "2",
        "footnote_body",
        "TEXT_VERIFIED",
        "일반 사양 표 소비 전력 행",
        "",
    ),
    (
        "I-1",
        "inkjet_ko",
        456,
        "DCP-T530DW/DCP-T535DW/DCP-T536DW 복사 3: 약 16W",
        459,
        "3 (DCP-T530DW/DCP-T535DW/DCP-T536DW) 단면 인쇄",
        "3",
        "footnote_body",
        "TEXT_VERIFIED",
        "소비 전력 복사 행(T530 그룹; 다른 모델 그룹 행도 같은 각주 3 을 쓰며 본문 전체에 두 그룹 문장이 모두 있음)",
        "각주 3 은 모델 그룹별 문장 둘(T530 그룹 / T730·T830·MFC-T930 그룹) — 본문 전체를 연결하고 body_parts 로 그룹을 구분",
    ),
    (
        "I-1",
        "inkjet_ko",
        456,
        "DCP-T536DW 복사 3: 약 16W 대기 4: 약 2.5W",
        459,
        "4 IEC 62301 Edition 2.0에 따라 측정되었습니다.",
        "4",
        "footnote_body",
        "TEXT_VERIFIED",
        "소비 전력 대기·절전·전원 Off 행(DCP-T530 그룹; DCP-T730 그룹은 같은 값·마커로 반복)",
        "",
    ),
    (
        "I-1",
        "inkjet_ko",
        456,
        "절전 4: 약 0.6W 전원 Off 4 5: 약 0.15W • DCP-T730DW/DCP-T735DW",
        459,
        "5 제품을 껐더라도 프린트 헤드 유지보수를 위해",
        "5",
        "footnote_body",
        "TEXT_VERIFIED",
        "소비 전력 전원 Off 행(DCP-T530 그룹)",
        "",
    ),
    (
        "I-1",
        "inkjet_ko",
        458,
        "소음 레벨 음압 6 인쇄",
        459,
        "6 소음은 인쇄 조건에 따라 달라집니다.",
        "6",
        "footnote_body",
        "TEXT_VERIFIED",
        "소음 레벨 행(p458) → 각주(p459, 1쪽 뒤)",
        "",
    ),
    # ── inkjet_ko 용지 입력 표(p459) ↔ 각주(p460) ── 감사 I-2 (번호 충돌: p459 머리에도 각주 1·2 가 있음)
    (
        "I-2",
        "inkjet_ko",
        459,
        "다용도 용지함 2 (DCP-T830DW/ DCP-T835DW/ MFC-T930DW/ MFC-T935DW) 용지 유형 1",
        460,
        "1 광택지의 경우 번짐 방지를 위해 출력 용지함에서",
        "1",
        "footnote_body",
        "TEXT_VERIFIED",
        "다용도 용지함 용지 유형 행",
        "마커 1 은 p459 용지 유형 행들과 p460 용지 출력 행에서 공통 사용 — 같은 인쇄 용지 사양 표의 각주(렌더로 확인)",
    ),
    (
        "I-2",
        "inkjet_ko",
        459,
        "다용도 용지함 2 (DCP-T830DW/ DCP-T835DW/ MFC-T930DW/ MFC-T935DW)",
        460,
        "2 광택지의 경우 다용도 용지함을 사용하는 것이 좋습니다.",
        "2",
        "footnote_body",
        "TEXT_VERIFIED",
        "다용도 용지함 행 제목의 마커 2(p459 머리에도 각주 2 가 있어 번호 충돌)",
        "",
    ),
    (
        "I-2",
        "inkjet_ko",
        459,
        "최대 용지 용량 3 최대 80매, 80gsm 일반 용지",
        460,
        "3 한 번에 Letter/A4 크기 이상인 용지 1매만",
        "3",
        "footnote_body",
        "TEXT_VERIFIED",
        "다용도 용지함(DCP-T830DW/T835DW/MFC-T930DW/T935DW) 최대 용지 용량 행. 용지 크기 3 도 같은 각주",
        "A4 이상은 1매 조건이 80매 값에 걸림",
    ),
    # ── inkjet_ko 컴퓨터 요구 사항 표(p462) ↔ 각주(p463) ── 감사 I-3 (B 보고와 일치)
    (
        "I-3",
        "inkjet_ko",
        462,
        "설치할 하드 디스크 공간 1 USB 2 유선 LAN 3 WLAN(Wi- Fi)",
        463,
        "1 소프트웨어를 설치하려면 인터넷 연결이 필요합니다.",
        "1",
        "footnote_body",
        "TEXT_VERIFIED",
        "컴퓨터 요구 사항 표 머리의 마커 1",
        "p462 인터페이스 사양에도 각주 1 이 따로 있어 번호 충돌 — 렌더로 OS 표 마커와 p463 목록의 대응 확인",
    ),
    (
        "I-3",
        "inkjet_ko",
        462,
        "설치할 하드 디스크 공간 1 USB 2 유선 LAN 3 WLAN(Wi- Fi)",
        463,
        "2 타사 USB 포트는 지원되지 않습니다.",
        "2",
        "footnote_body",
        "TEXT_VERIFIED",
        "컴퓨터 요구 사항 표 머리의 마커 2",
        "p462 인터페이스 사양에도 같은 문장의 각주 2 가 있어 번호 충돌 — 렌더로 대응 확인",
    ),
    (
        "I-3",
        "inkjet_ko",
        462,
        "설치할 하드 디스크 공간 1 USB 2 유선 LAN 3 WLAN(Wi- Fi)",
        463,
        "3 DCP-T830DW/DCP-T835DW/MFC-T930DW/MFC-T935DW만 해당됩니다.",
        "3",
        "footnote_body",
        "TEXT_VERIFIED",
        "컴퓨터 요구 사항 표 '유선 LAN' 열(모델 제한 조건이 각주에만 있음)",
        "",
    ),
    (
        "I-3",
        "inkjet_ko",
        462,
        "Windows 10 Home 4 5 인쇄 PC Fax 6 스캔",
        463,
        "4 WIA의 경우 1200 x 1200 해상도입니다.",
        "4",
        "footnote_body",
        "TEXT_VERIFIED",
        "컴퓨터 요구 사항 표 Windows 행",
        "",
    ),
    (
        "I-3",
        "inkjet_ko",
        462,
        "Windows 10 Home 4 5 인쇄 PC Fax 6 스캔",
        463,
        "5 Nuance™ PaperPort™ 14SE는 Windows 10",
        "5",
        "footnote_body",
        "TEXT_VERIFIED",
        "컴퓨터 요구 사항 표 Windows 행",
        "",
    ),
    (
        "I-3",
        "inkjet_ko",
        462,
        "Windows 10 Home 4 5 인쇄 PC Fax 6 스캔",
        463,
        "6 PC Fax는 흑백만 지원합니다.",
        "6",
        "footnote_body",
        "TEXT_VERIFIED",
        "컴퓨터 요구 사항 표 PC Fax 열",
        "",
    ),
    # ── laser_ko 전력(p623) ↔ 각주(p624) ── 감사 L-1
    (
        "L-1",
        "laser_ko",
        623,
        "대기 2 25 °C에서 약 43 W 절전 2 약 4.1 W",
        624,
        "2 제품이 ENERGY STAR Ver. 3.1 테스트 방법과 동일한",
        "2",
        "footnote_body",
        "TEXT_VERIFIED",
        "소비 전력 대기·절전 행",
        "",
    ),
    # ── laser_ko 팩스 사양 표 연속(p625 → p626) ── 감사 L-2 (각주가 아니라 표 제목·모델 조건이 앞 쪽에 있는 연속 표)
    (
        "L-2",
        "laser_ko",
        625,
        "팩스 사양 참고 이 기능은 MFC 모델에서 사용할 수 있습니다.",
        626,
        "바로 가기 (MFC-L2800DW/MFC-L2805DW) 10 위치",
        None,
        "table_continuation",
        "TEXT_VERIFIED",
        "팩스 사양 표: 제목·'MFC 모델' 조건·주소록 행은 p625, 바로 가기·그룹·동보 전송 행은 p626",
        "표 행이 쪽 경계에서 분리됨(p625 끝 주소록 ↔ p626 시작 바로 가기)",
    ),
    # ── laser_ko 스캐너 해상도(p626) ↔ 각주(p627) ── 감사 L-3
    (
        "L-3",
        "laser_ko",
        626,
        "Resolution(해상도) 2 • 최대 19200 x 19200 dpi",
        627,
        "2 Windows 10 및 Windows 11에서 WIA 드라이버를",
        "2",
        "footnote_body",
        "TEXT_VERIFIED",
        "스캐너 사양 해상도 행",
        "",
    ),
    # ── laser_ko 유선 LAN(p627) ↔ 각주(p628) ── 감사 L-4
    (
        "L-4",
        "laser_ko",
        627,
        "10Base-T/100Base-TX 3 무선 LAN IEEE 802.11a/b/g/n",
        628,
        "3 스트레이트 쓰루 카테고리 5(이상)",
        "3",
        "footnote_body",
        "TEXT_VERIFIED",
        "인터페이스 사양 유선 LAN 행",
        "",
    ),
    # ── laser_ko 토너 표(p630) ↔ 각주(p631) ── 감사 L-5
    (
        "L-5",
        "laser_ko",
        630,
        "대용량 토너: TN2530XL 약 3,000페이지 1 2",
        631,
        "1 대략적인 카트리지 용량은 ISO/IEC 19752에 따라",
        "1",
        "footnote_body",
        "TEXT_VERIFIED",
        "토너 카트리지 표 '대략적인 수명(페이지 출력량)' 열(두 지역 표 모두 같은 마커)",
        "",
    ),
    (
        "L-5",
        "laser_ko",
        630,
        "대용량 토너: TN2530XL 약 3,000페이지 1 2",
        631,
        "2 A4/Letter 단면 페이지",
        "2",
        "footnote_body",
        "TEXT_VERIFIED",
        "토너 카트리지 표 '대략적인 수명(페이지 출력량)' 열",
        "",
    ),
]


# 원본 PDF 쪽을 렌더해 마커 위치와 각주 본문을 사람이 시각 대조한 연결((감사 사례, 마커)). 2026-11-24, A.
RENDER_CHECKED = {
    ("I-1", "2"),
    ("I-1", "3"),
    ("I-1", "4"),
    ("I-1", "5"),
    ("I-1", "6"),
    ("L-1", "2"),
    ("I-2", "1"),
    ("I-2", "2"),
    ("I-2", "3"),
    ("I-3", "1"),
    ("I-3", "2"),
    ("I-3", "3"),
    ("I-3", "4"),
    ("I-3", "5"),
    ("I-3", "6"),
    ("L-2", None),
    ("L-3", "2"),
    ("L-4", "3"),
    ("L-5", "1"),
    ("L-5", "2"),
}


# 다음 각주 번호가 없는 마지막 각주/표 연속 구간의 끝을 원문 구절로 명시한다(임의 글자 수로 자르지 않는다).
END_ANCHORS = {
    ("I-1", "6"): "문서 크기 사양",
    ("I-2", "3"): "팩스 사양",
    ("L-2", None): "복사 사양",
    ("L-3", "2"): "프린터 사양",
    ("L-4", "3"): "지원되는 프로토콜 및 보안 기능",
    ("L-5", "2"): "드럼 유니트",
}


def build(chunks: dict) -> list[dict]:
    out = []
    for case, doc, sp, sa, tp, ta, marker, rel, status, scope, notes in SPECS:
        evidence = {
            "audit_ref": f"{AUDIT}#{case}",
            "basis": "원본 PDF 쪽 텍스트 앵커 대조",
            "pdf_sha256": PDF_SHA[doc],
            "verified_on": "2026-11-24",
        }
        link = make_link(
            chunks,
            document_id=doc,
            relation_type=rel,
            source_page=sp,
            source_anchor=sa,
            target_page=tp,
            target_anchor=ta,
            marker=marker,
            status=status,
            target_end_anchor=END_ANCHORS.get((case, marker)),
            scope_note=scope,
            evidence=evidence,
            review_notes=notes,
        )
        if (case, marker) in RENDER_CHECKED and status == "TEXT_VERIFIED":
            link["status"] = "VERIFIED"
            link["evidence"]["render_checked"] = True
            link["evidence"]["basis"] = "원본 PDF 쪽 텍스트 앵커 대조 + 렌더 시각 대조"
        out.append(link)
    return out


PDF_SHA = {
    "inkjet_ko": "8887de50224f50958ce4652873feb1761904176854e3f70517e6710a9d401287",
    "laser_ko": "b53fe97856ebb4cf5c7c1a1f0c21893452bd70337363a4e16e4f5b64e0992280",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--chunks", default="data/processed/chunks.jsonl")
    ap.add_argument("--out", default="data/footnote_links.jsonl")
    a = ap.parse_args()
    chunks = load_chunks(a.chunks)
    links = build(chunks)
    probs = [p for p in validate_links(links, chunks) if p.level == "error"]
    if probs:
        for p in probs:
            print(p)
        return 1
    write_links(a.out, links)
    # 기준 chunks_sha256 를 파일 단위로 기록(검증기·검색 로더가 시작할 때 불일치를 거부)
    meta = build_meta(a.chunks, a.out, len(chunks), len(links))
    meta_path = default_meta_path(a.out)
    meta_path.write_text(
        json.dumps(meta, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        f"{len(links)} links -> {a.out} (+ {meta_path.name}, chunks_sha256 {meta['chunks_sha256'][:12]})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
