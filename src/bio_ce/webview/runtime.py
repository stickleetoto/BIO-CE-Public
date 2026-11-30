# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The Microsoft WebView2 runtime the screens need (BIO_CE_V05_MODEL.md §8): which version is installed, read from
the registry (read only). Without it BIO CE says so and ends (it never falls back to another engine)."""

from __future__ import annotations

_CLIENT = r"{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"


def webview2_version() -> str | None:
    """The installed runtime's version, or None when it is not installed (or this is not Windows)."""
    try:
        import winreg
    except ImportError:
        return None
    places = ((winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{_CLIENT}"),
              (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Microsoft\EdgeUpdate\Clients\{_CLIENT}"),
              (winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\EdgeUpdate\Clients\{_CLIENT}"))
    for hive, key in places:
        try:
            with winreg.OpenKey(hive, key) as handle:
                version = str(winreg.QueryValueEx(handle, "pv")[0])
        except OSError:
            continue
        if version and version != "0.0.0.0":
            return version
    return None


__all__ = ["webview2_version"]
