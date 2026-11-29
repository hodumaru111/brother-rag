"""평가 실행의 재개 안전성(P0-3, D-05): 문항 완료 판정·API 기록 복구·설정/계약 스냅샷 불변.

final_live 하네스는 문항마다 records.jsonl → trace.jsonl → api/records.jsonl 순으로 추가(append)한다. 중간에 끊기면 일부 파일에만
행이 남는다. 예전에는 records.jsonl 만 보고 '끝난 문항'으로 건너뛰어 api 변환 행이 영구히 빠졌고, 시작할 때마다 config.json 을 덮어썼다.

규칙:
- 문항 완료 = records·trace·api 세 파일 모두에 한 행씩. 재개 시작 때 `reconcile_run` 이 세 파일을 대조한다.
  · records·trace 있음 + api 없음 → 저장된 기록만으로 API 변환 행을 복구(LLM·임베딩 호출 없음, 추가만 하므로 반복해도 중복 없음).
  · trace 없음(records 만 있음) 등 원자료가 모자라면 추정해서 만들지 않고 ResumeBlockedError.
  · api/trace 에만 있고 records 가 없는 qid, 같은 qid 중복, 훼손된 줄(JSON 오류)도 ResumeBlockedError.
- config.json(해석된 설정 스냅샷)·contract.json(평가셋·Gold·색인·채점 계약·git sha)은 처음 한 번만 원자적으로 쓰고, 재개 시에는
  비교만 한다. 다르면 ResumeConfigMismatchError — 새 설정은 새 run 폴더에서 평가한다. 기존 파일은 덮어쓰지 않는다.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path


class ResumeError(RuntimeError):
    """재개할 수 없다."""


class ResumeBlockedError(ResumeError):
    """복구에 필요한 원자료가 없거나 훼손됐다 — 추정해서 만들지 않는다."""


class ResumeConfigMismatchError(ResumeError):
    """기존 실행의 설정/계약과 지금 설정이 다르다 — 새 run 폴더를 써야 한다."""


def read_rows(path: Path) -> list[dict]:
    """jsonl 을 모두 읽는다. 파일이 없으면 []. 훼손된 줄(끊긴 쓰기 등)은 ResumeBlockedError(삭제·수정하지 않는다)."""
    path = Path(path)
    if not path.exists():
        return []
    out: list[dict] = []
    for n, ln in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not ln.strip():
            continue
        try:
            row = json.loads(ln)
        except ValueError as e:
            raise ResumeBlockedError(
                f"{path}:{n} 줄이 훼손됐다(끊긴 쓰기?) — 새 run 폴더를 사용하세요"
            ) from e
        if not isinstance(row, dict) or "qid" not in row:
            raise ResumeBlockedError(f"{path}:{n} 행에 qid 가 없다")
        out.append(row)
    return out


def append_row(path: Path, value: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(value, ensure_ascii=False) + "\n")
        f.flush()


def _canon(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_once(path: Path, obj: dict) -> None:
    """임시 파일에 쓴 뒤 교체(원자적). 호출 전에 파일이 없음을 확인한 경우에만 쓴다."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def prepare_run_dir(
    dest: Path,
    snapshot: dict,
    contract: dict,
    *,
    allow_git_change: bool = False,
) -> str:
    """실행 폴더의 설정 스냅샷·계약을 만들거나(최초) 비교한다(재개). "created" | "resumed" 반환.

    - config.json 이 있으면 snapshot 과 같아야 한다(다르면 ResumeConfigMismatchError, 덮어쓰지 않음).
    - 기록(records.jsonl)이 있는데 config.json 이 없으면 비교할 수 없으므로 ResumeBlockedError.
    - contract.json 이 있으면 git_sha 를 제외한 모든 항목이 같아야 한다(git_sha 는 allow_git_change 일 때만 무시).
      구형 실행(contract.json 없음)은 config.json 비교만 하고 계약은 새로 쓰지 않는다(없던 사실을 단정하지 않는다).
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    cfg_path, con_path = dest / "config.json", dest / "contract.json"
    has_records = (dest / "records.jsonl").exists()
    if cfg_path.exists():
        if _canon(json.loads(cfg_path.read_text(encoding="utf-8"))) != _canon(snapshot):
            raise ResumeConfigMismatchError(
                f"{cfg_path}: 기존 설정 스냅샷과 지금 해석된 설정이 다르다 — 덮어쓰지 않는다. 새 --out 폴더에서 새 run 으로 평가하세요"
            )
        state = "resumed"
    elif has_records:
        raise ResumeBlockedError(
            f"{dest}: records.jsonl 은 있는데 config.json 이 없어 설정 동일성을 확인할 수 없다"
        )
    else:
        _write_once(cfg_path, snapshot)
        state = "created"
    if con_path.exists():
        old = json.loads(con_path.read_text(encoding="utf-8"))
        keys = sorted((set(old) | set(contract)) - ({"git_sha"} if allow_git_change else set()))
        diff = [k for k in keys if _canon(old.get(k)) != _canon(contract.get(k))]
        if diff:
            raise ResumeConfigMismatchError(
                f"{con_path}: 평가 계약이 바뀌었다 {diff} — 새 --out 폴더에서 새 run 으로 평가하세요"
                + (" (코드 변경만이면 --allow-git-change)" if diff == ["git_sha"] else "")
            )
    elif state == "created":
        _write_once(con_path, contract)
    return state


def reconcile_run(dest: Path, convert: Callable[[dict], dict]) -> dict:
    """records·trace·api 를 대조해 재개 가능한 상태로 만든다. 보고 dict 를 돌려준다.

    convert(raw_record) → api 변환 행. LLM·임베딩을 부르지 않는 순수 변환이어야 한다(호출자 책임).
    복구는 api/records.jsonl 에 행을 추가하는 것뿐이며 기존 행은 건드리지 않는다.
    """
    dest = Path(dest)
    recs = read_rows(dest / "records.jsonl")
    trace = read_rows(dest / "trace.jsonl")
    api = read_rows(dest / "api" / "records.jsonl")
    sets: dict[str, dict[str, dict]] = {}
    for name, rows in (("records", recs), ("trace", trace), ("api", api)):
        by: dict[str, dict] = {}
        for r in rows:
            if r["qid"] in by:
                raise ResumeBlockedError(f"{dest}: {name} 에 같은 qid 중복 {r['qid']}")
            by[r["qid"]] = r
        sets[name] = by
    orphan = sorted((set(sets["api"]) | set(sets["trace"])) - set(sets["records"]))
    if orphan:
        raise ResumeBlockedError(
            f"{dest}: records 에 없는 qid 가 trace/api 에 있다 {orphan[:5]} — 어느 쪽이 정본인지 알 수 없어 재개하지 않는다"
        )
    no_trace = sorted(set(sets["records"]) - set(sets["trace"]))
    if no_trace:
        raise ResumeBlockedError(
            f"{dest}: trace 없는 문항 {no_trace[:5]} — 복구에 필요한 원자료 부족(BLOCKED). 추정 생성하지 않는다. 새 run 폴더에서 다시 평가하세요"
        )
    repaired: list[str] = []
    for q, raw in sets["records"].items():
        if q not in sets["api"]:
            append_row(dest / "api" / "records.jsonl", convert(raw))
            repaired.append(q)
    return {
        "n_records": len(recs),
        "n_trace": len(trace),
        "n_api_before": len(api),
        "n_api_after": len(api) + len(repaired),
        "repaired_api": repaired,
        "done": sorted(sets["records"]),
    }
