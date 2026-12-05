<!-- Copyright 2026 stickleetoto | Apache-2.0 -->
# Endurance test (manual run only)

Checks for hours that BIO CE never loses a memory while several programs write at once and are killed at random. It is
not part of the pytest suite (no file here starts with `test_`) and no CI job runs it.

- `endurance.py`: the orchestrator, the writers (three MCP servers over stdio and one app-role process), the checker
  that runs after every cycle (integrity, every acknowledged write still there, `-wal` size, revision chains) and the
  final backup → restore → compare. The first failure stops everything and keeps the evidence (databases, ledgers,
  logs, seed).
- `run_endurance.ps1`: runs it on a frozen copy of one commit in a new folder under `%LOCALAPPDATA%\Temp\bt`, e.g.
  `.\run_endurance.ps1 -Commit HEAD -Label smoke -Minutes 3 -CycleMinutes 1.5`.
- `wal_sampler.ps1`: optional, beside a run: the largest `-wal` sizes while the writers run
  (`.\wal_sampler.ps1 -Work <the run's work folder>`).

Synthetic data only. Every child process installs `tests/sandbox.py`, so a run never reaches the user's real data or
AI tool settings.
