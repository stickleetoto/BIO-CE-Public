# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""PyInstaller entry point for the Windows desktop application.

v0.5 V6 (BIO_CE_V05_MODEL.md §8): the webview screens. The Tk screens were removed in V7.
"""


def main() -> int:
    from bio_ce.webview.app import run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
