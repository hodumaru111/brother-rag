# 개발 환경 한 번에 설정 (Windows PowerShell)
#   powershell -ExecutionPolicy Bypass -File scripts\setup_env.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$py = $null
foreach ($c in @("py -3.12", "py -3.14", "py -3.13", "py -3.11", "python")) {
    try { Invoke-Expression "$c --version" | Out-Null; $py = $c; break } catch {}
}
if (-not $py) { throw "Python 3.11~3.14 가 필요합니다. https://www.python.org 에서 3.12 설치 (3.14도 가능)" }
Write-Host "▶ Python: $(Invoke-Expression "$py --version")"

if (-not (Test-Path .venv)) { Invoke-Expression "$py -m venv .venv" }
. .\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip -q
Write-Host "▶ 패키지 설치 (pyproject.toml 고정 버전)"
pip install -q -e ".[all]"

if (Test-Path .git) { pre-commit install } else { Write-Host "⚠ git 저장소가 아니라 pre-commit 훅은 나중에 설치" }
if (-not (Test-Path .env)) { Copy-Item .env.example .env; Write-Host "▶ .env 생성 — API 키를 채우세요" }
New-Item -ItemType Directory -Force -Path data\raw, data\processed, data\index | Out-Null

Write-Host "▶ 환경 점검"
python scripts\doctor.py --fix-names
Write-Host "`n다음: .\.venv\Scripts\Activate.ps1 → python -m brag.run --config configs\experiments\smoke.yaml --eval eval\dev_template.jsonl"
