"""평가 실행의 재개 안전성(P0-3, D-05): 문항 완료 판정·API 기록 복구·설정/계약 스냅샷 불변.

final_live 하네스는 문항마다 records.jsonl → trace.jsonl → api/records.jsonl 순으로 추가(append)한다. 중간에 끊기면 일부 파일에만
행이 남는다. 예전에는 records.jsonl 만 보고 '끝난 문항'으로 건너뛰어 api 변환 행이 영구히 빠졌고, 시작할 때마다 config.json 을 덮어썼다.

규칙:
- 문항 완료 = records·trace·api 세 파일 모두에 한 행씩. 재개 시작 때 `reconcile_run` 이 세 파일을 대조한다.
  · records·trace 있음 + api 없음 → 저장된 기록만으로 API 변환 행을 복구(LLM·임베딩 호출 없음, 추가만 하므로 반복해도 중복 없음).
  · trace 없음(records 만 있음) 등 원자료가 모자라면 추정해서 만들지 않고 ResumeBlockedError.
  · api/trace 에만 있고 records 가 없는 qid, 같은 qid 중복, 훼손된 줄(JSON 오류)도 ResumeBlockedError.
- config.json(해석된 설정 스냅샷)·contract.json(평가셋·Gold·**실제 자산 파일 해시**·채점 계약·git sha)은 처음 한 번만 배타적으로 쓰고, 재개 시에는
  비교만 한다. 다르면 ResumeConfigMismatchError — 새 설정은 새 run 폴더에서 평가한다. 기존 파일은 덮어쓰지 않는다.
- **계약 없는 기록은 이어 쓰지 않는다**(구형 실행·계약 작성 전 중단): 소급 생성하지 않고 ResumeBlockedError. 기록이 아직 없는 초기화 중단만 계약을 마저 만든다.
- 동시 실행: `run_lock`(실행 폴더 단일 실행자 잠금)과 배타적 파일 생성으로 두 실행자가 기록·복구·초기화를 섞지 못하게 한다.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable
from pathlib import Path

from .run_lock import run_lock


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


def _write_once(path: Path, obj: dict) -> bool:
    """임시 파일에 쓴 뒤 **배타적으로** 연결한다(os.link: 이미 있으면 FileExistsError → 덮어쓰지 않고 False). 만들었으면 True.

    두 실행자가 동시에 초기화해도 먼저 연결한 쪽의 파일만 남고, 진 쪽은 기존 파일을 읽어 비교한다(os.replace 는 마지막 쓰기가 이긴다).
    """
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.link(tmp, path)
        return True
    except FileExistsError:
        return False
    finally:
        tmp.unlink(missing_ok=True)


_HASH_MEMO: dict[tuple[str, int, int], str] = {}


def sha256_cached(path: Path) -> str:
    """파일 SHA-256(같은 프로세스에서 크기·수정시각이 같으면 재계산하지 않는다)."""
    p = Path(path)
    st = p.stat()
    k = (str(p.resolve()), st.st_size, st.st_mtime_ns)
    if k not in _HASH_MEMO:
        _HASH_MEMO[k] = sha256_file(p)
    return _HASH_MEMO[k]


def asset_manifest(cfg: dict) -> dict:
    """실행이 읽는 **실제 자산 파일**의 내용 해시: 청크 파일·색인 폴더의 모든 파일(index_meta·벡터 배치)·facts. 경로가 아니라 파일 이름+SHA-256 이라 기계가 달라도 같다.

    메타 파일(index_meta.json)만 같고 청크·벡터 내용이 바뀐 경우를 계약 불일치로 잡기 위한 것이다. 없는 경로는 {"missing": 이름} 으로 남는다(조용히 건너뛰지 않음).
    """
    out: dict = {}
    data = cfg.get("data", {})
    ch = data.get("chunks")
    if ch:
        p = Path(ch)
        out["chunks"] = {p.name: sha256_cached(p)} if p.is_file() else {"missing": p.name}
    idx = data.get("index_dir")
    if idx:
        d = Path(idx)
        files = sorted(x for x in d.rglob("*") if x.is_file()) if d.is_dir() else []
        out["index"] = (
            {x.relative_to(d).as_posix(): sha256_cached(x) for x in files}
            if files
            else {"missing": d.name}
        )
    facts = {}
    for sec in ("selector", "reasoning", "relation"):
        f = (cfg.get("optimization", {}).get(sec) or {}).get("facts")
        if isinstance(f, str):
            fp = Path(f)
            facts[f"{sec}:{fp.name}"] = sha256_cached(fp) if fp.is_file() else "missing"
    if facts:
        out["facts"] = facts
    return out


def _has_run_data(dest: Path) -> bool:
    """이미 실행 기록(행)이 있는가 — records·trace·api 중 하나라도 비어 있지 않으면 True."""
    return any(
        (dest / f).exists() and (dest / f).stat().st_size > 0
        for f in ("records.jsonl", "trace.jsonl", "api/records.jsonl")
    )


def _compare_contract(con_path: Path, contract: dict, allow_git_change: bool) -> None:
    old = json.loads(con_path.read_text(encoding="utf-8"))
    keys = sorted((set(old) | set(contract)) - ({"git_sha"} if allow_git_change else set()))
    diff = [k for k in keys if _canon(old.get(k)) != _canon(contract.get(k))]
    if diff:
        raise ResumeConfigMismatchError(
            f"{con_path}: 평가 계약이 바뀌었다 {diff} — 새 --out 폴더에서 새 run 으로 평가하세요"
            + (" (코드 변경만이면 --allow-git-change)" if diff == ["git_sha"] else "")
        )


def _compare_config(cfg_path: Path, snapshot: dict) -> None:
    if _canon(json.loads(cfg_path.read_text(encoding="utf-8"))) != _canon(snapshot):
        raise ResumeConfigMismatchError(
            f"{cfg_path}: 기존 설정 스냅샷과 지금 해석된 설정이 다르다 — 덮어쓰지 않는다. 새 --out 폴더에서 새 run 으로 평가하세요"
        )


def prepare_run_dir(
    dest: Path,
    snapshot: dict,
    contract: dict,
    *,
    allow_git_change: bool = False,
) -> str:
    """실행 폴더의 설정 스냅샷·계약을 만들거나(최초) 비교한다(재개). "created" | "resumed" 반환.

    정식(신규 strict) 평가의 규칙 — 계약 없는 기록을 임의로 이어 쓰지 않는다:
    - config.json·contract.json 이 모두 있으면 둘 다 비교(config 전체, contract 는 git_sha 제외 — `allow_git_change` 일 때만 git_sha 도 무시).
    - **실행 기록이 이미 있는데 계약이 없거나(구형 실행 포함) 설정이 없으면** ResumeBlockedError. 없던 계약을 소급 생성하지 않고 기존 기록은 건드리지 않는다.
    - 기록이 아직 없는 초기화 중단(config 만 있음)은 같은 snapshot 일 때만 계약을 마저 만든다(created). contract 만 있고 config 가 없으면 항상 차단.
    - 파일 생성은 배타적(`_write_once`) — 동시 초기화에서 한 쪽 내용만 남고 다른 쪽은 비교한다.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    cfg_path, con_path = dest / "config.json", dest / "contract.json"
    has_data = _has_run_data(dest)
    if con_path.exists() and not cfg_path.exists():
        raise ResumeBlockedError(
            f"{dest}: contract.json 만 있고 config.json 이 없다 — 어느 쪽이 정본인지 알 수 없어 재개하지 않는다"
        )
    if cfg_path.exists():
        _compare_config(cfg_path, snapshot)
        if con_path.exists():
            _compare_contract(con_path, contract, allow_git_change)
            return "resumed"
        if has_data:
            raise ResumeBlockedError(
                f"{dest}: 실행 기록이 있는데 contract.json 이 없다(구형 실행이거나 계약 작성 전 중단) — 계약을 소급 생성하지 않는다. "
                "새 --out 폴더에서 새 run 으로 평가하세요(과거 결과는 역사적 재현 모드로만 집계)"
            )
        if not _write_once(
            con_path, contract
        ):  # 초기화 중단: 기록이 없으므로 계약만 마저 만든다(동시 생성이면 비교)
            _compare_contract(con_path, contract, allow_git_change)
        return "created"
    if has_data:
        raise ResumeBlockedError(
            f"{dest}: 실행 기록은 있는데 config.json 이 없어 설정 동일성을 확인할 수 없다"
        )
    if not _write_once(cfg_path, snapshot):  # 동시 초기화에서 졌다 → 기존 파일과 비교
        _compare_config(cfg_path, snapshot)
    if not _write_once(con_path, contract):
        _compare_contract(con_path, contract, allow_git_change)
    return "created"


def reconcile_run(dest: Path, convert: Callable[[dict], dict]) -> dict:
    """records·trace·api 를 대조해 재개 가능한 상태로 만든다. 보고 dict 를 돌려준다.

    convert(raw_record) → api 변환 행. LLM·임베딩을 부르지 않는 순수 변환이어야 한다(호출자 책임).
    복구는 api/records.jsonl 에 행을 추가하는 것뿐이며 기존 행은 건드리지 않는다.
    """
    with run_lock(
        Path(dest)
    ):  # 두 실행자가 동시에 복구해 api 행이 중복되는 것을 막는다(같은 폴더에 한 명)
        return _reconcile_locked(Path(dest), convert)


def _reconcile_locked(dest: Path, convert: Callable[[dict], dict]) -> dict:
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
