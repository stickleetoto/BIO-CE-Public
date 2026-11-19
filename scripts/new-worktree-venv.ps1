# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
<#
.SYNOPSIS
Gives a git worktree its own virtual environment, so its tests run its own code.

.DESCRIPTION
A worktree that borrows the main checkout's .venv imports the main checkout's code wherever PYTHONPATH is not
passed on: the MCP SDK starts a stdio server with a minimal environment, so `python -m bio_ce mcp-stdio` loaded
the main checkout's bio_ce (found 2026-11-19). This makes <worktree>\.venv from the same base Python, copies the
main venv's installed packages (the pinned dependencies; nothing is downloaded), and links bio_ce to the
worktree's own src folder, as `pip install -e .` would. tests/worktree_guard.py stops a test run whose bio_ce,
in the tests or in a server they start, comes from anywhere else.

.EXAMPLE
powershell -File scripts\new-worktree-venv.ps1 -Worktree E:\work\my-worktree
#>
param(
    [string]$Worktree = (Get-Location).Path,
    [string]$From = ""
)
$ErrorActionPreference = "Stop"
$Worktree = (Resolve-Path $Worktree).Path
if (-not $From) {
    $common = (git -C $Worktree rev-parse --path-format=absolute --git-common-dir).Trim()
    $From = Split-Path -Parent $common
}
$source = Join-Path $From ".venv"
$target = Join-Path $Worktree ".venv"
if ($source -eq $target) { throw "This is the main checkout; it keeps its own .venv." }
if (-not (Test-Path (Join-Path $source "pyvenv.cfg"))) { throw "No virtual environment at $source." }
if (Test-Path $target) { throw "$target already exists; remove it first to make it again." }
$base = (Get-Content (Join-Path $source "pyvenv.cfg") | Where-Object { $_ -like "executable = *" }) -replace "^executable = ", ""
& $base -m venv --without-pip $target
if ($LASTEXITCODE) { throw "python -m venv failed ($LASTEXITCODE)" }
$packages = Join-Path $target "Lib\site-packages"
# Everything installed, except the main checkout's own editable link and package metadata.
robocopy (Join-Path $source "Lib\site-packages") $packages /E /NFL /NDL /NJH /NJS /NP `
    /XF "__editable__.*" /XD "__pycache__" "bio_community_edition-*.dist-info" | Out-Null
if ($LASTEXITCODE -ge 8) { throw "copying the packages failed (robocopy $LASTEXITCODE)" }
$global:LASTEXITCODE = 0
Set-Content -Path (Join-Path $packages "__editable__.bio_community_edition.pth") -Value (Join-Path $Worktree "src") `
    -Encoding ascii
$python = Join-Path $target "Scripts\python.exe"
$found = & $python -I -c "import bio_ce, sys; sys.stdout.write(bio_ce.__file__)"
$expected = Join-Path $Worktree "src\bio_ce"
if (-not $found.StartsWith($expected, [StringComparison]::OrdinalIgnoreCase)) {
    throw "bio_ce comes from $found, not $expected"
}
"OK $python -> $found"
