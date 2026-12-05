# Copyright 2026 stickleetoto | Apache-2.0
# Endurance test (manual run only): runs endurance.py on a frozen copy of one commit (git archive of src and tests), so
# the checkout may change while it runs. Synthetic data only, in a new folder under %LOCALAPPDATA%\Temp\bt (checked;
# every child process also installs tests/sandbox.py).
# usage: run_endurance.ps1 -Commit <sha> -Label <name> [-Minutes 240] [-CycleMinutes 10] [-Seed <n>] [-Python <exe>]
param([Parameter(Mandatory)][string]$Commit, [Parameter(Mandatory)][string]$Label, [double]$Minutes = 240,
      [double]$CycleMinutes = 10, [int]$Seed = 0, [string]$Python = "")
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
if (-not $Python) { $Python = Join-Path $repo ".venv\Scripts\python.exe" }
if (-not (Test-Path -LiteralPath $Python)) { "STOP: no Python at $Python (give -Python)"; exit 21 }
$local = $env:LOCALAPPDATA
if (-not $local -or -not (Test-Path -LiteralPath $local)) { "STOP: LOCALAPPDATA is not set to a folder"; exit 20 }
if ($Seed -eq 0) { $Seed = Get-Random -Minimum 1 -Maximum 1000000 }
$base = Join-Path $local "Temp\bt"
$work = Join-Path $base "endurance-$Label-$(Get-Date -Format 'MMdd-HHmm')"
if (-not ([IO.Path]::GetFullPath($work)).StartsWith([IO.Path]::GetFullPath($base) + "\")) { "STOP: work folder"; exit 20 }
$code = Join-Path $work "code"
New-Item -ItemType Directory -Force $code | Out-Null
$archive = Join-Path $work "code.tar"
git -C $repo archive --format=tar -o $archive $Commit src tests
if ($LASTEXITCODE -ne 0) { "STOP: git archive failed"; exit 22 }
tar -xf $archive -C $code
Remove-Item $archive
$drive = (Split-Path -Qualifier $work).TrimEnd(":")
$free = [math]::Round((Get-PSDrive $drive).Free / 1GB, 1)
"start $(Get-Date -Format s) | commit $Commit | seed $Seed | minutes $Minutes | cycle $CycleMinutes | work $work | free $free GB"
if ($free -lt 2) { "STOP: under 2 GB free"; exit 3 }
$env:BIO_CE_REAL_LOCALAPPDATA = $local
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
& $Python -I "$PSScriptRoot\endurance.py" orchestrate --work $work --code $code --seed $Seed --minutes $Minutes --cycle-minutes $CycleMinutes
$exit = $LASTEXITCODE
"end $(Get-Date -Format s) | exit $exit | work $work"
exit $exit
