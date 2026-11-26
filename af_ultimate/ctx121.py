"""#121(6b4fa98) 컨텍스트 기술(줄 단위 추출 context_select, 질문별 근거 수 adaptive_k)을 AF 단위(Unit) 위에서 쓰는 얇은 어댑터. #121 코드는 수정·복사하지 않고 불러온다.
#121 파이프라인 안에서 이 기술을 켜면 AF 조립기보다 먼저(또는 조립 결과 위에서) 청크 텍스트를 바꾸므로, 통합 후보(U1)는 파이프라인 쪽 옵션을 끄고 이 어댑터를 조립 뒤에 적용한다."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path

DEFAULT_121 = Path(os.environ["AF_INTEG121"]) if os.environ.get("AF_INTEG121") else None
_select = None


def load_select():
    """brag.generate.select(#121) 를 가져온다. 현재 소스에 없으면 #121 작업 트리 파일을 모듈로 불러온다(읽기 전용)."""
    global _select
    if _select is not None:
        return _select
    try:
        from brag.generate import select as s

        _select = s
    except ImportError:
        if DEFAULT_121 is None:
            raise ImportError(
                "brag.generate.select(#121) 가 현재 소스에 없습니다. #121 작업 트리를 AF_INTEG121 로 지정하세요"
            ) from None
        p = DEFAULT_121 / "src/brag/generate/select.py"
        spec = importlib.util.spec_from_file_location("integ121_select", p)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _select = m
    return _select


def adaptive_k(n_subqueries: int, per=2, lo=2, hi=5) -> int:
    """#121 pipeline.py 와 같은 식: k = clamp(per × max(1, 하위 검색어 수), lo, hi)."""
    return max(lo, min(hi, per * max(1, n_subqueries)))


def _protect_steps(orig: str, selected: str) -> str:
    """절차 번호 줄(STEP)은 줄 선택에서 잘리지 않게 되살린다(일반 규칙: 절차는 한 줄이 빠지면 단계가 어긋남). 빠진 구간 표시(…)는 다시 계산."""
    from .text import STEP

    lines = [ln.strip() for ln in orig.split("\n") if ln.strip()]
    kept = {ln for ln in selected.split("\n") if ln != S_GAP}
    keep = [i for i, ln in enumerate(lines) if ln in kept or STEP.match(ln)]
    out, prev = [], -1
    for i in keep:
        if prev >= 0 and i != prev + 1:
            out.append(S_GAP)
        out.append(lines[i])
        prev = i
    if keep and keep[-1] != len(lines) - 1:
        out.append(S_GAP)
    return "\n".join(out)


S_GAP = "…"


def apply_select(
    units,
    queries,
    max_chars=250,
    by_rank=(1200, 800, 500),
    window=1,
    head_lines=2,
    tokenize=None,
    protect_steps=False,
):
    """Unit 목록의 청크 본문을 #121 select_lines 로 줄여 새 Unit 목록을 돌려준다(ID·쪽·모델 보존, 순위=목록 순서)."""
    S = load_select()
    tok = tokenize or S.simple_tokenize
    out = []
    for n, u in enumerate(units):
        t = S.select_lines(
            u.chunk.text,
            list(queries),
            tok,
            max_chars=(by_rank[n] if n < len(by_rank) else max_chars),
            window=window,
            head_lines=head_lines,
        )
        if protect_steps and t != u.chunk.text:
            t = _protect_steps(u.chunk.text, t)
        out.append(
            type(u)(
                chunk=u.chunk.model_copy(update={"text": t}),
                origin=u.origin,
                sources=list(u.sources),
                dropped=list(u.dropped),
            )
        )
    return out
