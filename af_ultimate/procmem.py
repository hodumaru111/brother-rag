"""현재 프로세스 메모리(외부 의존성 없음). 측정 불가면 None(=UNAVAILABLE) — 0 과 구분한다.

- rss_mb      : 지금 작업 집합(Windows WorkingSetSize / POSIX 현재 RSS 는 표준 라이브러리로 얻을 수 없어 None)
- peak_rss_mb : 프로세스 시작 뒤 최대 작업 집합(Windows PeakWorkingSetSize / POSIX ru_maxrss)
두 값은 다른 지표다(peak ≥ rss). CPU 시간·지연과 따로 기록한다.

이전 구현이 Windows 에서 0 을 돌려준 원인: GetCurrentProcess() 의 의사 핸들(-1)을 ctypes 기본 int(32비트)로 넘겨
64비트에서 잘못된 핸들이 되었고, GetProcessMemoryInfo 의 실패 반환값을 확인하지 않아 0 으로 채워진 구조체를 그대로 읽었다.
"""

from __future__ import annotations

import sys


def _win() -> dict | None:
    import ctypes
    from ctypes import wintypes

    class PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (n, ctypes.c_size_t)
            for n in (
                "PeakWorkingSetSize",
                "WorkingSetSize",
                "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage",
                "QuotaNonPagedPoolUsage",
                "PagefileUsage",
                "PeakPagefileUsage",
            )
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.GetCurrentProcess.argtypes = []
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC), wintypes.DWORD]
    pmc = PMC()
    pmc.cb = ctypes.sizeof(PMC)
    if not psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
        return None
    if pmc.WorkingSetSize == 0:  # 살아 있는 프로세스의 작업 집합이 0 일 수 없음 → 측정 실패로 본다
        return None
    return {
        "rss_mb": pmc.WorkingSetSize / 2**20,
        "peak_rss_mb": pmc.PeakWorkingSetSize / 2**20,
        "method": "win32.GetProcessMemoryInfo",
    }


def _posix() -> dict | None:
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if not peak:
        return None
    return {
        "rss_mb": None,
        "peak_rss_mb": peak / (2**20 if sys.platform == "darwin" else 1024),
        "method": "resource.ru_maxrss(peak only)",
    }


def snapshot() -> dict:
    """{'rss_mb', 'peak_rss_mb', 'method', 'status': OK|UNAVAILABLE}"""
    try:
        r = _win() if sys.platform == "win32" else _posix()
    except Exception:  # noqa: BLE001 - 측정 실패는 값 없음으로 기록
        r = None
    if r is None:
        return {"rss_mb": None, "peak_rss_mb": None, "method": None, "status": "UNAVAILABLE"}
    return r | {"status": "OK"}


def rss_mb() -> float | None:
    return snapshot()["rss_mb"]
