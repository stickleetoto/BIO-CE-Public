# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

<#
.SYNOPSIS
Install the pre-push check for every worktree of this repository (owner decision 2026-11-24).

.DESCRIPTION
Copies .githooks/pre-push, scripts/prepush_check.py and the positive control tests/fixtures/boundary_canary.txt
into -Target, a folder outside every checkout, and points
the repository's core.hooksPath at it. Worktrees share that setting, so a push from any of them is checked, also
from a branch older than the hook. Records where gitleaks (the pinned 8.30.1 executable) and the private-name hash
file are (bioce.gitleaks, bioce.privateHashes). Run it again after the hook changes.

.EXAMPLE
pwsh -File scripts\install_prepush.ps1 -Target <folder> -Gitleaks <gitleaks.exe> -PrivateHashes <hash file>
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Target,
    [Parameter(Mandatory = $true)][string]$Gitleaks,
    [Parameter(Mandatory = $true)][string]$PrivateHashes
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$pinned = (Select-String -LiteralPath (Join-Path $repo 'scripts\prepush_check.py') -Pattern '^GITLEAKS_SHA256 = "([0-9a-f]{64})"').Matches[0].Groups[1].Value
if (-not (Test-Path -LiteralPath $Gitleaks -PathType Leaf)) { throw "No gitleaks at $Gitleaks" }
$actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $Gitleaks).Hash.ToLowerInvariant()
if ($actual -ne $pinned) { throw "gitleaks SHA-256 $actual is not the pinned $pinned" }
if (-not (Test-Path -LiteralPath $PrivateHashes -PathType Leaf)) { throw "No hash file at $PrivateHashes" }
$full = [IO.Path]::GetFullPath($Target)
$top = (git -C $repo rev-parse --show-toplevel).Trim() -replace '/', '\'
if ($full.TrimEnd('\').StartsWith($top.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase)) {
    throw "Put the hook outside the checkout (a branch without it would then push unchecked)."
}
New-Item -ItemType Directory -Force $full | Out-Null
# The hook is a shell script: keep LF line endings.
$hook = [IO.File]::ReadAllText((Join-Path $repo '.githooks\pre-push')) -replace "`r`n", "`n"
[IO.File]::WriteAllText((Join-Path $full 'pre-push'), $hook, [Text.UTF8Encoding]::new($false))
Copy-Item -LiteralPath (Join-Path $repo 'scripts\prepush_check.py') -Destination (Join-Path $full 'prepush_check.py') -Force
# The positive control's public made-up identifier (the hash list's canary line must find it on every run).
Copy-Item -LiteralPath (Join-Path $repo 'tests\fixtures\boundary_canary.txt') -Destination (Join-Path $full 'boundary_canary.txt') -Force
git -C $repo config core.hooksPath ($full -replace '\\', '/')
git -C $repo config bioce.gitleaks $Gitleaks
git -C $repo config bioce.privateHashes $PrivateHashes
"installed: core.hooksPath -> $full"
