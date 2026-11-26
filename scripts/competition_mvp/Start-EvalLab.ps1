# One-command launcher for the Evaluation Lab web UI (local only, 127.0.0.1).  Usage:  .\scripts\competition_mvp\Start-EvalLab.ps1
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
  Write-Output 'Creating .venv (Python 3.12) ...'
  py -3.12 -m venv (Join-Path $root '.venv')
  & $py -m pip install -q -e "$root[dev]"
}
& $py -c "import streamlit, pandas, openpyxl, yaml" 2>$null
if ($LASTEXITCODE -ne 0) {
  & $py -m pip install -q -r (Join-Path $PSScriptRoot 'ui\requirements-ui.txt')
}
$env:PYTHONUTF8 = '1'
& (Join-Path $root '.venv\Scripts\streamlit.exe') run (Join-Path $PSScriptRoot 'ui\app.py') --server.address 127.0.0.1
