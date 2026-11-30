"""로컬 cross-encoder 재정렬 (optimization.local_rerank, 기본 꺼짐).

Hybrid 후보 candidates 개를 (질문, 청크 본문) 쌍으로 로컬 모델에 넣어 관련도 점수를 매기고 높은 순서로
다시 줄 세운다. LLM 호출이 없어 평가 토큰이 늘지 않는다. 모델은 서버를 켤 때 한 번 불러온다
(파이프라인 안에서 인터넷 호출 금지: 모델 파일은 미리 받아 둔 로컬 캐시에서만 읽는다).

- search_weight: 재정렬 점수에 검색 순위를 섞는 비율 (0 이면 재정렬 점수만). 검색이 확실히 잡은 근거
  (숫자·메뉴 이름이 그대로 맞는 청크)가 재정렬로 밀려나지 않게 한다.
- ensure_models: 질문 모델이 2개 이상이면 본문에 각 모델 이름이 나오는 근거를 최소 per_model 개 남긴다.
"""

from __future__ import annotations

from typing import Any

from brag.models import in_scope_codes
from brag.runtime import current_deadline
from brag.schemas import Chunk


def _minmax(xs: list[float]) -> list[float]:
    lo, hi = min(xs), max(xs)
    return [0.0] * len(xs) if hi == lo else [(x - lo) / (hi - lo) for x in xs]


class CrossEncoderReranker:
    def __init__(
        self,
        model: str,
        *,
        candidate_k: int,
        max_chars: int,
        batch_size: int = 8,
        device: str = "cpu",
        max_length: int = 512,
        search_weight: float = 0.0,
        cache_dir: str | None = None,
        quantize: str | None = None,
    ) -> None:
        if candidate_k < 1 or max_chars < 1 or batch_size < 1:
            raise ValueError("local_rerank candidates·max_chars·batch_size 는 1 이상이어야 합니다")
        if quantize not in (None, "", "int8"):
            raise ValueError("local_rerank.quantize 는 int8 만 지원합니다")
        if not 0.0 <= search_weight <= 1.0:
            raise ValueError("local_rerank.search_weight 는 0~1 이어야 합니다")
        self.candidate_k = candidate_k
        self.max_chars = max_chars
        self.batch_size = batch_size
        self.search_weight = search_weight
        try:
            from sentence_transformers import CrossEncoder
        except ImportError as e:  # 선택 의존성 (rerank 그룹)
            raise RuntimeError(
                "optimization.local_rerank 에는 sentence-transformers 가 필요합니다 (pip install -e .[rerank])"
            ) from e
        # local_files_only: 실행 중 모델 내려받기(외부 호출)를 막는다. 캐시에 없으면 시작할 때 실패.
        # cache_dir: .env 의 HF_HOME 과 모델 캐시 위치가 다를 때 설정으로 지정한다
        # quantize=int8: 큰 LLM 기반 리랭커(예: Qwen3-Reranker-4B)를 GPU 메모리에 맞추려고 8비트로 올린다 (bitsandbytes)
        model_kwargs: dict[str, Any] = {}
        if quantize == "int8":
            from transformers import BitsAndBytesConfig

            model_kwargs["quantization_config"] = BitsAndBytesConfig(load_in_8bit=True)
        self.model: Any = CrossEncoder(
            model,
            device=device,
            max_length=max_length,
            local_files_only=True,
            cache_folder=cache_dir,
            **({"model_kwargs": model_kwargs} if model_kwargs else {}),
        )

    def _predict(self, pairs: list[tuple[str, str]]) -> Any:
        """점수 계산. 요청 Deadline 이 묶여 있으면 배치 사이마다 한도를 확인해 넘기면 멈춘다(배치 도중은 멈출 수 없다).
        배치 구성이 같아(batch_size 단위, 입력 순서 그대로) 한도 안에서는 한 번에 계산한 것과 같은 점수다."""
        deadline = current_deadline()
        if deadline is None or len(pairs) <= self.batch_size:
            return self.model.predict(pairs, batch_size=self.batch_size, show_progress_bar=False)
        out: list[Any] = []
        for i in range(0, len(pairs), self.batch_size):
            deadline.check("rerank")
            part = self.model.predict(
                pairs[i : i + self.batch_size], batch_size=self.batch_size, show_progress_bar=False
            )
            out.extend(part)
        return out

    def rerank(self, question: str, chunks: list[Chunk]) -> list[Chunk]:
        """관련도 높은 순서로 정렬한 청크 (입력 순서 = 검색 순위). 점수가 같으면 검색 순서를 지킨다."""
        if len(chunks) < 2:
            return list(chunks)
        pairs = [(question, c.text[: self.max_chars]) for c in chunks]
        raw = self._predict(pairs)
        scores = [float(s) for s in raw]
        if self.search_weight > 0:
            # 두 점수의 단위가 달라 후보 안에서 0~1 로 맞춘 뒤 섞는다. 검색 점수는 순위(1위=1, 꼴찌=0)로 쓴다
            # (보강 근거처럼 다른 검색에서 온 후보도 같은 기준으로 비교되게)
            n = len(chunks)
            prior = [1 - i / (n - 1) for i in range(n)]
            w = self.search_weight
            scores = [(1 - w) * r + w * p for r, p in zip(_minmax(scores), prior, strict=True)]
        order = sorted(range(len(chunks)), key=lambda i: (-scores[i], i))
        return [chunks[i] for i in order]


def ensure_models(chunks: list[Chunk], models: list[str], k: int, per_model: int) -> list[Chunk]:
    """질문 모델이 2개 이상일 때 상위 k 개 안에 본문이 각 모델 이름을 적은 근거를 per_model 개 이상 남긴다.

    모자란 모델은 k 개 밖에서 그 모델 이름이 나오는 가장 높은 순위 청크를 가져오고, 상위 k 개 중 순위가 가장
    낮으면서 빼도 다른 모델의 몫이 per_model 아래로 내려가지 않는 청크와 바꾼다. 바꿀 청크가 없으면 그대로 둔다.
    질문 문구로 분기하지 않고, 질문에서 추출한 모델 코드와 청크 본문의 모델 표기만 본다.
    반환: 상위 k 개(원래 순위 순서) + 나머지(원래 순위 순서).
    """
    if per_model < 1 or len(models) < 2 or len(chunks) <= k:
        return list(chunks)
    names = [set(in_scope_codes(c.text)) for c in chunks]
    top, rest = list(range(k)), list(range(k, len(chunks)))

    def have(m: str) -> int:
        return sum(m in names[i] for i in top)

    for m in models:
        while have(m) < per_model:
            add = next((i for i in rest if m in names[i]), None)
            if add is None:
                break
            drop = next(
                (
                    i
                    for i in reversed(top)
                    if all(have(x) > per_model for x in models if x in names[i])
                ),
                None,
            )
            if drop is None:
                break
            top.remove(drop)
            rest.remove(add)
            top.append(add)
            rest.append(drop)
    return [chunks[i] for i in sorted(top)] + [chunks[i] for i in sorted(rest)]


def _page_seq(chunk_id: str) -> tuple[str, int] | None:
    """'문서:p0555:0004' -> ('문서:p0555', 4). 형식이 다르면 None."""
    head, sep, seq = chunk_id.rpartition(":")
    return (head, int(seq)) if sep and seq.isdigit() else None


def expand_neighbors(
    selected: list[Chunk], pool: list[Chunk], max_add: int, max_seq: int = 200
) -> list[Chunk]:
    """같은 쪽 이웃 조각 넣기 (small-to-big). 반환: selected 뒤에 붙일 청크 (최대 max_add 개).

    선택 근거에 같은 쪽 조각(순번 max_seq 이하 = 조각 청크, 표 사실 문장 제외)이 2개 이상이면 그 쪽은 내용이
    여러 조각으로 이어지는 것으로 보고, 선택된 순번 사이의 빈 조각과 마지막 다음 조각을 pool(재정렬 후보)에서
    찾아 넣는다. 쪽 순서는 선택 근거 안에서 가장 먼저 나온 순서, 같은 쪽 안에서는 순번 순서다.
    질문 문구가 아니라 chunk_id 의 쪽·순번만 본다.
    """
    if max_add < 1:
        return []
    have = {c.chunk_id for c in selected}
    by_id = {c.chunk_id: c for c in pool}
    pages: dict[str, list[int]] = {}
    for c in selected:
        ps = _page_seq(c.chunk_id)
        if ps and ps[1] <= max_seq:
            pages.setdefault(ps[0], []).append(ps[1])
    out: list[Chunk] = []
    for page, seqs in pages.items():
        if len(seqs) < 2:
            continue
        lo, hi = min(seqs), max(seqs)
        for s in [*range(lo + 1, hi), hi + 1]:
            cid = f"{page}:{s:04d}"
            if cid in by_id and cid not in have:
                out.append(by_id[cid])
                have.add(cid)
                if len(out) >= max_add:
                    return out
    return out


def next_subchunks(selected: list[Chunk], lookup, max_add: int, max_seq: int = 200) -> list[Chunk]:
    """뽑힌 조각마다 같은 쪽의 바로 다음 조각을 근거 순위 순서로 더한다 (쪽당 1개만 뽑혀도 작동).

    lookup(chunk_id) -> Chunk | None 은 전체 청크 저장소 조회다(재정렬 후보 밖이어도 가져온다).
    표 사실 문장(순번 max_seq 초과)은 대상이 아니다. chunk_id 의 쪽·순번만 본다.
    """
    if max_add < 1:
        return []
    have = {c.chunk_id for c in selected}
    out: list[Chunk] = []
    for c in selected:
        ps = _page_seq(c.chunk_id)
        if not ps or ps[1] >= max_seq:
            continue
        cid = f"{ps[0]}:{ps[1] + 1:04d}"
        if cid in have:
            continue
        nxt = lookup(cid)
        if nxt is None:
            continue
        out.append(nxt)
        have.add(cid)
        if len(out) >= max_add:
            break
    return out
