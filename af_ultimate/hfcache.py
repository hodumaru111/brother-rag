"""로컬 cross-encoder 모델 캐시(Hugging Face hub 폴더) 찾기 — 내려받지 않는다.

우선순위(먼저 지정된 것 하나만 사용):
  1. 명시 인자(--hf-cache) 2. AF_HF_CACHE 3. HF_HUB_CACHE 4. HF_HOME/hub 5. ~/.cache/huggingface/hub (HF 기본값)
AF_HF_CACHE·--hf-cache 에는 hub 폴더나 그 상위(HF_HOME 형태) 어느 쪽을 줘도 된다: 'models--…' 가 바로 아래 없고
'hub/models--…' 가 있으면 hub 를 쓴다(HF_HOME/hub/hub 같은 중복 연결 방지).
돌려주는 경로는 sentence-transformers CrossEncoder(cache_folder=…)·huggingface_hub 의 cache_dir 와 같은 'hub' 폴더다.
"""

from __future__ import annotations

import os
from pathlib import Path

MODEL = "BAAI/bge-reranker-v2-m3"


def _repo_dir(model: str) -> str:
    return "models--" + model.replace("/", "--")


def candidates(explicit: str | None = None) -> list[tuple[str, Path]]:
    out = []
    if explicit:
        out.append(("--hf-cache", Path(explicit)))
    if os.environ.get("AF_HF_CACHE"):
        out.append(("AF_HF_CACHE", Path(os.environ["AF_HF_CACHE"])))
    if os.environ.get("HF_HUB_CACHE"):
        out.append(("HF_HUB_CACHE", Path(os.environ["HF_HUB_CACHE"])))
    if os.environ.get("HF_HOME"):
        out.append(("HF_HOME/hub", Path(os.environ["HF_HOME"]) / "hub"))
    out.append(("default", Path.home() / ".cache" / "huggingface" / "hub"))
    return out


def resolve(explicit: str | None = None, model: str = MODEL) -> dict:
    """{'status': OK|BLOCKED, 'hub': 경로|None, 'source': 어디서 왔는지, 'snapshot': 경로, 'reason': …}.
    가장 우선인 지정값 하나만 본다(뒤 순위로 몰래 넘어가지 않음). 모델 스냅샷이 없으면 BLOCKED."""
    src, p = candidates(explicit)[0]
    rd = _repo_dir(model)
    hub = p
    if not (p / rd).is_dir() and (p / "hub" / rd).is_dir():
        hub = p / "hub"  # HF_HOME 형태로 지정한 경우
    res = {"source": src, "given": str(p), "hub": str(hub), "model": model}
    snaps = sorted((hub / rd / "snapshots").glob("*")) if (hub / rd / "snapshots").is_dir() else []
    snaps = [s for s in snaps if any(s.glob("*.json"))]
    if not hub.is_dir():
        return res | {"status": "BLOCKED", "reason": f"캐시 폴더 없음: {hub}"}
    if not snaps:
        return res | {
            "status": "BLOCKED",
            "reason": f"{model} 스냅샷 없음({hub / rd}). 승인 없이 내려받지 않습니다",
        }
    return res | {"status": "OK", "snapshot": str(snaps[-1])}
