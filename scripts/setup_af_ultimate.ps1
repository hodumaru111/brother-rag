<#
.SYNOPSIS
  PR #123(AF Ultimate 및 #121 통합 후보 교차 성능 검증) 로컬 검증 환경 초기화. 유료 API 호출·신규 임베딩 없음.

.DESCRIPTION
  1) 저장소·Python·의존성 확인  2) 팀 공유 드라이브의 데이터 패키지(ZIP) 검증·설치  3) 환경변수 설정  4) 계획 모드 + 무료 mock 실행(10개 후보)
  - 데이터(청크·색인·캐시)는 Git/Release 에 올리지 않는다(CONTRIBUTING §5: 재배포 허가 없음 → 팀 공유 드라이브로 전달 + SHA 확인).
  - 이미 정상 설치돼 있으면 패키지 없이 통과한다. 기존 파일과 SHA 가 다르면 덮어쓰지 않고 중단한다.
  - API 키는 읽거나 출력·저장하지 않는다(설정 여부만 표시).

.EXAMPLE
  # 팀 공유 드라이브에서 받은 패키지 폴더를 지정하고, 환경변수를 현재 셸에 남기려면 점(.) 로 실행
  . .\scripts\setup_af_ultimate.ps1 -PackageDir "D:\team-share\brother-rag"
  # 캐시·캡처(팀 승인 후 전달된 선택 패키지)까지 설치: -IncludeCaches
#>
[CmdletBinding()]
param(
  [string]$PackageDir = $env:AF_TEAM_DATA_DIR,
  [string]$Python = $env:AF_PYTHON,
  [switch]$IncludeCaches,
  [switch]$SkipPlan,
  [switch]$SkipMock,
  [switch]$CheckOnly,
  [switch]$RerankPreflight   # 실제 로컬 Cross-Encoder 사전 점검(API 0·다운로드 0). 실패 시 중단
)
$ErrorActionPreference = "Stop"
$Packages = @(
  @{ Name = "CORE"; File = "BROTHER_RAG_PR123_TEAM_DATA_CORE.zip"; Sha = "6b3f7a6803e6df8ec7a789723ada511a9689ac4c163fb3a9e01e25fef0d90867"; Required = $true },
  @{ Name = "OPTIONAL_CACHES"; File = "BROTHER_RAG_PR123_TEAM_DATA_OPTIONAL_CACHES.zip"; Sha = "be65500125888b51021b57ff4ba55b5105754793bf7b162e8df391000731e86e"; Required = $false }
)
function Fail($m) { Write-Host "[FAIL] $m" -ForegroundColor Red; throw $m }
function Ok($m) { Write-Host "[ OK ] $m" -ForegroundColor Green }
function Info($m) { Write-Host "[ .. ] $m" }
function Sha256Of($p) { (Get-FileHash -LiteralPath $p -Algorithm SHA256).Hash.ToLower() }

# 1) 저장소·Python·의존성
$Root = (& git rev-parse --show-toplevel 2>$null)
if (-not $Root) { Fail "git 저장소 안에서 실행하세요 (PR #123 브랜치 체크아웃 루트)." }
$Root = (Resolve-Path $Root).Path
foreach ($need in @("src\brag", "af_ultimate", "configs\experiments\AF_C1_aftf.yaml", "eval\dev_team.jsonl")) {
  if (-not (Test-Path (Join-Path $Root $need))) { Fail "PR #123 브랜치가 아닙니다(누락: $need). exp/A-af-ultimate-c-cross-validation-20261125 를 체크아웃하세요." }
}
Ok "저장소: $Root (브랜치 $(& git rev-parse --abbrev-ref HEAD))"
if (-not $Python) {
  foreach ($c in @((Join-Path $Root ".venv\Scripts\python.exe"), "python")) {
    try { $p = (Get-Command $c -ErrorAction Stop).Source; $Python = $p; break } catch {}
  }
}
if (-not $Python) { Fail "Python 을 찾지 못했습니다. -Python <경로> 또는 `$env:AF_PYTHON 을 지정하세요." }
$ver = & $Python -c "import sys;print('%d.%d'%sys.version_info[:2])"
if ([version]$ver -lt [version]"3.11") { Fail "Python 3.11 이상이 필요합니다(현재 $ver)." }
$missing = & $Python -c "import importlib.util as u;print(' '.join(m for m in ['pydantic','yaml','openai','rank_bm25','kiwipiepy','numpy'] if u.find_spec(m) is None))"
if ($missing.Trim()) { Fail "누락된 패키지: $missing  → 저장소 가상환경에서 'pip install -e .[retrieve]' 등으로 설치하세요(자동 설치 안 함)." }
Ok "Python $ver ($Python), 의존성 확인"

# 2) 데이터 패키지
$Work = Join-Path $Root ".cache\b2-chunk-optimization"
$Reg = Join-Path $Work "_af_pkg"; New-Item -ItemType Directory -Force $Reg | Out-Null
function Test-Installed($name) {
  $m = Join-Path $Reg "$name.MANIFEST.json"
  if (-not (Test-Path $m)) { return $false }
  $meta = Get-Content $m -Raw -Encoding UTF8 | ConvertFrom-Json
  $bad = @()
  foreach ($f in $meta.files) {
    $t = Join-Path $Root $f.path
    if (-not (Test-Path -LiteralPath $t)) { $bad += "누락 $($f.path)" }
    elseif ((Sha256Of $t) -ne $f.sha256) { $bad += "SHA 불일치 $($f.path)" }
  }
  if ($bad.Count) { Write-Host ("  " + ($bad | Select-Object -First 8) -join "`n  ") -ForegroundColor Yellow; return $false }
  return $true
}
function Install-Package($pkg) {
  if (Test-Installed $pkg.Name) { Ok "$($pkg.Name): 이미 정상 설치됨 — 다운로드·복사 생략"; return }
  if ($CheckOnly) { Fail "$($pkg.Name): 설치되지 않았거나 손상됨(-CheckOnly)" }
  if (-not $PackageDir) { Fail "$($pkg.Name) 설치 필요: 팀 공유 드라이브의 패키지 폴더를 -PackageDir 또는 `$env:AF_TEAM_DATA_DIR 로 지정하세요(데이터는 Git/Release 로 배포하지 않음)." }
  $zip = Join-Path $PackageDir $pkg.File
  if (-not (Test-Path -LiteralPath $zip)) { Fail "패키지 없음: $zip (팀 공유 드라이브에서 받으세요)" }
  if ((Sha256Of $zip) -ne $pkg.Sha) { Fail "$($pkg.File) SHA256 불일치(기대 $($pkg.Sha)). 손상 또는 다른 버전 — 사용하지 마세요." }
  Ok "$($pkg.File) SHA256 확인"
  $tmp = Join-Path $Reg ("tmp_" + $pkg.Name); if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp }
  Expand-Archive -LiteralPath $zip -DestinationPath $tmp -Force
  $meta = Get-Content (Join-Path $tmp "MANIFEST.json") -Raw -Encoding UTF8 | ConvertFrom-Json
  $conflicts = @(); $todo = @()
  foreach ($f in $meta.files) {
    $src = Join-Path $tmp $f.path
    if (-not (Test-Path -LiteralPath $src)) { Fail "패키지 내부 파일 누락: $($f.path)" }
    if ((Sha256Of $src) -ne $f.sha256) { Fail "패키지 내부 SHA 불일치: $($f.path)" }
    $dst = Join-Path $Root $f.path
    if (Test-Path -LiteralPath $dst) { if ((Sha256Of $dst) -ne $f.sha256) { $conflicts += $f.path } }
    else { $todo += $f }
  }
  if ($conflicts.Count) {
    Remove-Item -Recurse -Force $tmp
    Fail ("기존 파일과 SHA 가 달라 중단합니다(덮어쓰지 않음). 직접 확인하세요:`n  " + (($conflicts | Select-Object -First 10) -join "`n  "))
  }
  foreach ($f in $todo) {
    $dst = Join-Path $Root $f.path
    New-Item -ItemType Directory -Force (Split-Path $dst) | Out-Null
    Copy-Item -LiteralPath (Join-Path $tmp $f.path) -Destination $dst
  }
  Copy-Item (Join-Path $tmp "MANIFEST.json") (Join-Path $Reg "$($pkg.Name).MANIFEST.json") -Force
  Remove-Item -Recurse -Force $tmp
  Ok "$($pkg.Name): $($meta.files.Count)개 확인, 새로 설치 $($todo.Count)개"
  if (-not (Test-Installed $pkg.Name)) { Fail "$($pkg.Name): 설치 후 검증 실패" }
}
foreach ($pkg in $Packages) {
  if ($pkg.Required -or $IncludeCaches) { Install-Package $pkg }
  else { Info "$($pkg.Name): 건너뜀(캐시·캡처는 팀 승인 후 -IncludeCaches). 계획·mock 에는 필요 없음" }
}

# 3) 환경변수 (현재 셸). API 키는 읽지 않고 설정 여부만 표시
$env:AF_WORK = $Work
$env:PYTHONPATH = "src;."
$env:PYTHONUTF8 = "1"; $env:PYTHONIOENCODING = "utf-8"; $env:PYTHONDONTWRITEBYTECODE = "1"
$env:AF_ULT_SESS_ROOT = Join-Path $Work "af_ultimate\live_sessions"
New-Item -ItemType Directory -Force $env:AF_ULT_SESS_ROOT | Out-Null   # 기존 세션 폴더는 건드리지 않음
$env:AF_PYTHON = $Python
Ok ("환경변수 설정 (OPENAI_API_KEY: " + $(if ($env:OPENAI_API_KEY) { "설정됨(값 미출력)" } else { "미설정 — 계획·mock 은 불필요" }) + ")")
if ($CheckOnly) { Ok "점검 완료"; return }

# 4) 계획 + 무료 mock (10개 후보)
Push-Location $Root
try {
  $sel = Join-Path $Work "af_ultimate\preflight\stage1_selection.json"
  $Q = @((Get-Content $sel -Raw -Encoding UTF8 | ConvertFrom-Json).qids)
  $AF = @("AF-07d", "AF-ULT-BAL", "AF-ULT-LITE", "AF-ULT-ACC", "AF-U1-LITE-SEL", "AF-U1-BAL-SEL")
  $CC = @("C0-121", "C2-121", "C1-121", "C1C2-121")
  $script:results = @()
  function Run-Step($label, $argv) {
    $out = & $Python -m af_ultimate.live_run @argv 2>&1 | Out-String
    $okc = ($LASTEXITCODE -eq 0)
    $script:results += [pscustomobject]@{ Step = $label; Result = $(if ($okc) { "PASS" } else { "FAIL" }) }
    if (-not $okc) { Write-Host $out.Substring([Math]::Max(0, $out.Length - 1200)) -ForegroundColor Red }
  }
  if (-not $SkipPlan) {
    Run-Step "plan AF 6팔" (@("--arms") + $AF + @("--qids") + $Q + @("--max-usd", "0.06", "--max-calls", "300"))
    Run-Step "plan C 4팔" (@("--arms") + $CC + @("--qids") + $Q + @("--max-usd", "0.06", "--max-calls", "300"))
  }
  if (Test-Path (Join-Path (Join-Path $Root "af_ultimate") "rr_preflight.py")) {  # 로컬 리랭커 통합 브랜치(R 팔)
    $RA = @("R3-ADAPT-RR", "R1-BAL-RR", "R1-BAL-K5", "R2-LITE-RR", "R2-LITE-K5", "R3-ACC-RR", "R3-ACC-K5", "R1-TOP8", "R2-TOP10")
    foreach ($a in $RA) { Run-Step "plan $a" (@("--arms", $a, "--qids") + $Q + @("--max-usd", "0.08", "--max-calls", "400")) }
    if ($RerankPreflight) {
      $o = & $Python -m af_ultimate.rr_preflight (Join-Path $Work "rr_preflight.json") 2>&1 | Out-String
      $okc = ($LASTEXITCODE -eq 0)
      $script:results += [pscustomobject]@{ Step = "reranker preflight"; Result = $(if ($okc) { "PASS" } else { "FAIL" }) }
      if (-not $okc) { Write-Host $o.Substring([Math]::Max(0, $o.Length - 900)) -ForegroundColor Red }
    }
  }
  if (-not $SkipMock) {
    $ts = Get-Date -Format "yyyyMMddHHmmss"
    Run-Step "mock AF 6팔" (@("--mock", "--approve-live", "--session", "SETUP-AF-$ts", "--arms") + $AF + @("--qids", $Q[0], $Q[1], "--max-usd", "0.05", "--max-calls", "200"))
    Run-Step "mock C 4팔" (@("--mock", "--approve-live", "--session", "SETUP-C-$ts", "--arms") + $CC + @("--qids", $Q[0], $Q[1], "--max-usd", "0.05", "--max-calls", "200"))
  }
  $script:results | Format-Table -AutoSize | Out-String | Write-Host
  if ($script:results | Where-Object { $_.Result -eq "FAIL" }) { Fail "일부 단계 실패" }
  Ok "초기화 완료 — 실제 실행은 docs/AF_ULTIMATE_CROSS_VALIDATION.md §3 (OPENAI_API_KEY 는 본인 환경에서만 설정)"
} finally { Pop-Location }
