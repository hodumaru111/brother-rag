# Secure launcher for an APPROVED paid self-evaluation run. Never prints/stores the API key.
# Usage: .\scripts\competition_mvp\Run-CompetitionMVP.ps1 -Plan <abs> -Approval <abs> -Run <abs new dir> -ApprovePaid [-Resume] [-ClearStop]
#        [-EnvFile <path to .env that holds OPENAI_API_KEY>]  # optional: reads ONLY OPENAI_API_KEY from it, in-process
param(
 [Parameter(Mandatory=$true)][string]$Plan,
 [Parameter(Mandatory=$true)][string]$Approval,
 [Parameter(Mandatory=$true)][string]$Run,
 [switch]$ApprovePaid,[switch]$Resume,[switch]$ClearStop,
 [string]$EnvFile
)
$ErrorActionPreference='Stop'
if (-not $ApprovePaid) { throw 'Separate explicit -ApprovePaid and matching approval JSON are required.' }
foreach ($p in @($Plan,$Approval,$Run)) {
 if (-not [IO.Path]::IsPathRooted($p)) { throw 'Absolute paths are required.' }
}
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) { throw "Missing venv python: $py (see docs/COMPETITION_MVP_QUICK_START.md step 2)" }
$cli = Join-Path $PSScriptRoot 'competition_cli.py'
$planData=Get-Content -LiteralPath $Plan -Raw -Encoding UTF8 | ConvertFrom-Json
if ($planData.scope -ne 'SELF_EVALUATION') { throw 'Only approved self evaluations are allowed.' }
$names=@()
foreach ($target in $planData.targets) {
 if ($target.kind -eq 'LOCAL') { $names+='OPENAI_API_KEY' }
 elseif ($target.kind -eq 'VM' -and $target.auth_scheme -eq 'bearer') { $names+=$target.auth_env }
}
$names=@($names | Sort-Object -Unique)
foreach ($name in $names) {
 if ($name -notin @('OPENAI_API_KEY','BRAG_SELF_EVAL_TOKEN')) { throw 'Unapproved credential environment name.' }
}
$oldDotenv=$env:PYTHON_DOTENV_DISABLED
$exitCode=1
try {
 $env:PYTHON_DOTENV_DISABLED='1'
 foreach ($name in $names) {
  $value = $null
  if ($EnvFile -and $name -eq 'OPENAI_API_KEY') {
   foreach ($line in Get-Content -LiteralPath $EnvFile -Encoding UTF8) {
    if ($line -match '^\s*OPENAI_API_KEY\s*=\s*(.*)$') { $value = $Matches[1].Trim().Trim('"').Trim("'") }
   }
   if (-not $value) { throw 'OPENAI_API_KEY not found in -EnvFile' }
  } else {
   $secret=Read-Host ('Secure input for '+$name) -AsSecureString
   if ($secret.Length -eq 0) { $secret.Dispose();throw 'Empty credential is not accepted.' }
   $ptr=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($secret)
   try { $value=[Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr) }
   finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr);$secret.Dispose() }
  }
  Set-Item -LiteralPath ('Env:\'+$name) -Value $value
 }
 $cliArgs=@('competition-run','--plan',$Plan,'--approval',$Approval,'--out',$Run,'--approve-paid')
 if ($Resume) { $cliArgs+='--resume' }
 if ($ClearStop) { $cliArgs+='--clear-stop' }
 & $py -E -B -X utf8 -u $cli @cliArgs
 $exitCode=$LASTEXITCODE
} finally {
 foreach ($name in $names) { Remove-Item -LiteralPath ('Env:\'+$name) -ErrorAction SilentlyContinue }
 $env:PYTHON_DOTENV_DISABLED=$oldDotenv
 Write-Output ('Exit code: '+$exitCode)
 Write-Output ('Results: '+$Run)
}
