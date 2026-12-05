# Copyright 2026 stickleetoto | Apache-2.0
# Endurance test (manual run): the -wal sizes while the endurance run writes (the checker sees them only after a
# cycle's writers stopped). Reads file sizes every 2 s (no file is opened), keeps the largest, writes one line a minute
# and a final line when the run's SUMMARY.json appears. usage: wal_sampler.ps1 -Work <endurance work folder>
param([Parameter(Mandatory)][string]$Work)
$cap = 64MB
$log = Join-Path $Work "logs\wal_samples.log"
$max = @{ memories = 0L; control = 0L }; $samples = 0; $over = 0; $last = Get-Date
while (-not (Test-Path (Join-Path $Work "SUMMARY.json"))) {
    foreach ($name in "memories", "control") {
        $file = Join-Path $Work "data\$name.sqlite3-wal"
        $size = if (Test-Path $file) { (Get-Item -LiteralPath $file -Force).Length } else { 0L }
        if ($size -gt $max[$name]) { $max[$name] = $size }
        if ($size -gt $cap) { $over++ }
    }
    $samples++
    if (((Get-Date) - $last).TotalSeconds -ge 60) {
        Add-Content $log ("{0} samples {1} max memories-wal {2} control-wal {3} over-cap {4}" -f (Get-Date -Format s), $samples, $max.memories, $max.control, $over)
        $last = Get-Date
    }
    Start-Sleep -Seconds 2
}
Add-Content $log ("FINAL {0} samples {1} max memories-wal {2} control-wal {3} over-cap(64MB) {4}" -f (Get-Date -Format s), $samples, $max.memories, $max.control, $over)
