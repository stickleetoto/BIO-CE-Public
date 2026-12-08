# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

<#
.SYNOPSIS
Commit only after the full non-UI tests and the data_safety bundle pass (owner rule, 2026-11-21).

.DESCRIPTION
Runs, on exactly what will be committed (it refuses unstaged changes and untracked files under src, tests,
benchmarks, scripts, packaging):
  1. the full non-UI suite without the time-limit tests (pytest -m "not ui and not timing", side by side),
  2. the time-limit tests, one at a time (pytest -m "timing and not ui"; D-169, owner 2026-12-08: side by side they
     measured the shared CPU, not the code), and
  3. the data_safety bundle (pytest -m data_safety),
in a scratch sandbox (TEMP, TMP, LOCALAPPDATA, USERPROFILE, HOME, CODEX_HOME and CLAUDE_CONFIG_DIR point into it),
with this checkout's own .venv. Each run leaves JUnit XML in the evidence folder and one row in its README.md.
Only when all three pass does it run "git commit -F <message file>". Otherwise it commits nothing, prints the failing
test names, and exits 1.

.EXAMPLE
pwsh -File scripts\commit.ps1 -MessageFile msg.txt -Name stop-wrapper -Evidence <evidence folder>
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$MessageFile,
    # A short label for the JUnit file names.
    [string]$Name = "commit",
    # Folder of JUnit XML files with a README.md log; defaults to $env:BIO_CE_EVIDENCE_DIR.
    [string]$Evidence = $env:BIO_CE_EVIDENCE_DIR,
    # Extra pytest arguments for the non-UI run (default: 8 workers).
    [string[]]$Workers = @("--numprocesses=8", "--dist=load"),
    # This run repeats an earlier one of the same tree that failed (the -Name of that run) and why it is repeated.
    # Every row it writes, and the commit row, then say "RETRY" (owner 2026-11-22: until the cause of an unstable
    # test is found, a pass after a retry is shown as one in the evidence log).
    [string]$RetryOf = "",
    [string]$RetryReason = ""
)
if ($RetryOf -and -not $RetryReason) { throw "Give -RetryReason with -RetryOf (which test failed, and why repeat)." }
$retryNote = if ($RetryOf) { "**RETRY of ``$RetryOf``** ($RetryReason) — " } else { "" }
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $repo
if (-not $Evidence -or -not (Test-Path -LiteralPath $Evidence -PathType Container)) {
    throw "Give -Evidence (or set BIO_CE_EVIDENCE_DIR) to an existing folder for the JUnit files."
}
if (-not (Test-Path -LiteralPath $MessageFile -PathType Leaf)) { throw "No message file: $MessageFile" }
$python = Join-Path $repo '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw "No .venv in this checkout (scripts\new-worktree-venv.ps1 makes one)." }

# The tested tree must be the committed tree.
git diff --quiet
if ($LASTEXITCODE) { throw "Unstaged changes: stage them (git add) or set them aside, so the tests run on the commit." }
$untracked = git ls-files --others --exclude-standard -- src tests benchmarks scripts packaging
if ($untracked) { throw "Untracked files would be tested but not committed:`n$($untracked -join "`n")" }
git diff --cached --quiet
if (-not $LASTEXITCODE) { throw "Nothing is staged." }

$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$sandbox = Join-Path ([IO.Path]::GetTempPath()) "bio-ce-commit-$stamp"
foreach ($dir in "temp", "local", "home", "codex", "claude") { New-Item -ItemType Directory -Force (Join-Path $sandbox $dir) | Out-Null }
$saved = @{}
foreach ($pair in @(@("TEMP", "temp"), @("TMP", "temp"), @("LOCALAPPDATA", "local"), @("USERPROFILE", "home"),
                    @("HOME", "home"), @("CODEX_HOME", "codex"), @("CLAUDE_CONFIG_DIR", "claude"))) {
    $saved[$pair[0]] = [Environment]::GetEnvironmentVariable($pair[0])
    [Environment]::SetEnvironmentVariable($pair[0], (Join-Path $sandbox $pair[1]))
}
$savedPath = $env:PYTHONPATH
Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue

$head = (git rev-parse --short HEAD).Trim()
$day = Get-Date -Format "yyyy-MM-dd"
$readme = Join-Path $Evidence "README.md"

function Read-Junit([string]$file) {
    [xml]$xml = Get-Content -LiteralPath $file -Raw -Encoding utf8
    $suites = @($xml.testsuites.testsuite)
    if (-not $suites[0]) { $suites = @($xml.testsuite) }
    $sum = { param($field) ($suites | Measure-Object -Property $field -Sum).Sum }
    $failed = @($xml.SelectNodes('//testcase[failure or error]') | ForEach-Object { "$($_.classname)::$($_.name)" })
    [pscustomobject]@{ Tests = & $sum tests; Failures = & $sum failures; Errors = & $sum errors
                       Skipped = & $sum skipped; Failed = $failed }
}

function Invoke-Bundle([string]$label, [string[]]$arguments, [string]$note) {
    $file = Join-Path $Evidence "${day}_${head}-wt_${Name}-${label}.xml"
    & $python -m pytest -q -p no:cacheprovider "--junitxml=$file" @arguments | Select-Object -Last 3 | Write-Host
    $code = $LASTEXITCODE
    $result = if (Test-Path -LiteralPath $file) { Read-Junit $file } else { $null }
    $state = if ($code -eq 0 -and $result -and $result.Tests -gt 0) { "passed" } elseif ($result -and $result.Tests -eq 0) { "**not run**" } else { "**failed**" }
    $counts = if ($result) { "$($result.Tests) / $($result.Failures) / $($result.Errors) / $($result.Skipped)" } else { "- / - / - / -" }
    Add-Content -LiteralPath $readme -Encoding utf8 -Value ("| ``{0}`` | {1} KST | {2} | {3} | {6}commit.ps1 ({4}): {5} |" -f
        (Split-Path -Leaf $file), $day, $state, $counts, $label, $note, $retryNote)
    [pscustomobject]@{ Ok = ($state -eq "passed"); Failed = if ($result) { $result.Failed } else { @("(no JUnit file; pytest exit $code)") } }
}

try {
    $subject = (Get-Content -LiteralPath $MessageFile -TotalCount 1 -Encoding utf8)
    $nonUi = Invoke-Bundle "nonui" (@("-m", "not ui and not timing") + $Workers) "before committing: $subject"
    $timing = Invoke-Bundle "timing" @("-m", "timing and not ui") "before committing (time-limit tests, one at a time): $subject"
    $safety = Invoke-Bundle "data-safety" @("-m", "data_safety") "before committing: $subject"
} finally {
    foreach ($key in $saved.Keys) { [Environment]::SetEnvironmentVariable($key, $saved[$key]) }
    if ($savedPath) { $env:PYTHONPATH = $savedPath }
    Remove-Item -LiteralPath $sandbox -Recurse -Force -ErrorAction SilentlyContinue
}
if (-not ($nonUi.Ok -and $timing.Ok -and $safety.Ok)) {
    Write-Host "NOT COMMITTED. Failing tests:"
    @($nonUi.Failed) + @($timing.Failed) + @($safety.Failed) | Sort-Object -Unique | ForEach-Object { Write-Host "  $_" }
    exit 1
}
git commit -q -F $MessageFile
if ($LASTEXITCODE) { Write-Host "git commit failed (exit $LASTEXITCODE)"; exit $LASTEXITCODE }
$commit = (git rev-parse --short HEAD).Trim()
Add-Content -LiteralPath $readme -Encoding utf8 -Value ("| (commit) | {0} KST | committed | - | {3}commit.ps1: ``{1}`` {2} (non-UI, time-limit and data_safety above passed on this tree) |" -f $day, $commit, $subject, $retryNote)
Write-Host "COMMITTED $commit"
exit 0
