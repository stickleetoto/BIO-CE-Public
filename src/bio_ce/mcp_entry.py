# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""PyInstaller entry point for the stdio MCP executable with connection-scoped permissions."""

from bio_ce.cli import main


if __name__ == "__main__":
    raise SystemExit(main())
