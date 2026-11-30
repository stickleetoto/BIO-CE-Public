# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""PyInstaller entry point for the Windows desktop application.

v0.5 V6 (BIO_CE_V05_MODEL.md §8): the webview screens. The Tk screens stay reachable with BIO_CE_TK=1 only until
V7 removes them.
"""

import os


def main() -> int:
    if os.environ.get("BIO_CE_TK") == "1":
        from bio_ce.desktop import run_desktop
        return run_desktop()
    from bio_ce.webview.app import run
    return run()


if __name__ == "__main__":
    raise SystemExit(main())
