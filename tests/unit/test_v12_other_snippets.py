# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.2 "Other AI tool" (owner 2026-12-07): the settings to paste, read back by real parsers.

An install path and a data path with spaces and Korean, arguments that start with "-", a quote and a trailing
backslash: the JSON snippet read by ``json``, the TOML snippet by ``tomllib``, and the command line split again by
Windows' own rules (CommandLineToArgvW) all give back exactly the command, the arguments and the token."""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tomllib
import unittest

from bio_ce import other_tools
from bio_ce.connections import SERVER_NAME
from bio_ce.control_store import _new_token
from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE

EXE = r"C:\Users\테스트 사용자\AppData\Local\Programs\BIO CE\MCP\BIO-CE-MCP.exe"
DB = r"C:\Users\테스트 사용자\AppData\Local\BIO-CE\data\memories.sqlite3"
ARGS = ("-m", "bio_ce", "mcp-stdio", "--db", DB, "--project", "bio-ce-personal", "--namespace", "default",
        "--connection", "conn_0123456789abcdef", 'say "hi"', "C:\\folder with space\\", "tab\there", "")


def split_windows(line: str) -> list[str]:
    shell32 = ctypes.WinDLL("shell32")
    kernel32 = ctypes.WinDLL("kernel32")
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(ctypes.c_wchar_p)
    shell32.CommandLineToArgvW.argtypes = (ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int))
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    count = ctypes.c_int()
    argv = shell32.CommandLineToArgvW(line, ctypes.byref(count))
    try:
        return [argv[index] for index in range(count.value)]
    finally:
        kernel32.LocalFree(ctypes.cast(argv, ctypes.c_void_p))


class SnippetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.token = _new_token(other_tools.TOKEN_PREFIX)
        self.made = other_tools.snippets(EXE, ARGS, self.token)

    def test_the_names_are_the_products_own(self):
        self.assertEqual(other_tools.SERVER_NAME, SERVER_NAME)
        self.assertEqual(other_tools.TOKEN_ENVIRONMENT_VARIABLE, TOKEN_ENVIRONMENT_VARIABLE)
        self.assertEqual(self.made.env_name, "BIO_CE_CONNECTION_TOKEN")

    def test_json_reads_back_exactly(self):
        data = json.loads(self.made.json)
        self.assertEqual(list(data), ["mcpServers"])
        self.assertEqual(list(data["mcpServers"]), ["bio-ce"])
        entry = data["mcpServers"]["bio-ce"]
        self.assertEqual(entry["command"], EXE)
        self.assertEqual(entry["args"], list(ARGS))
        self.assertEqual(entry["env"], {"BIO_CE_CONNECTION_TOKEN": self.token})
        self.assertIn("테스트 사용자", self.made.json, "Korean stays readable")

    def test_toml_reads_back_exactly(self):
        data = tomllib.loads(self.made.toml)
        self.assertEqual(list(data), ["mcp_servers"])
        self.assertEqual(list(data["mcp_servers"]), ["bio-ce"])
        entry = data["mcp_servers"]["bio-ce"]
        self.assertEqual(entry["command"], EXE)
        self.assertEqual(entry["args"], list(ARGS))
        self.assertEqual(entry["env"], {"BIO_CE_CONNECTION_TOKEN": self.token})
        self.assertTrue(self.made.toml.startswith("[mcp_servers.bio-ce]\n"))

    def test_toml_escapes_every_control_character(self):
        odd = "".join(chr(code) for code in range(0, 32)) + "\x7f" + '\\"'
        self.assertEqual(tomllib.loads(other_tools.toml_snippet(odd, [odd], odd))["mcp_servers"]["bio-ce"],
                         {"command": odd, "args": [odd], "env": {"BIO_CE_CONNECTION_TOKEN": odd}})

    def test_the_command_line_splits_back_to_the_same_arguments(self):
        line = self.made.command_line
        self.assertNotIn(self.token, line, "the token goes in the environment variable, not the command line")
        self.assertEqual(subprocess.list2cmdline([EXE, *ARGS]), line)
        if sys.platform == "win32":
            self.assertEqual(split_windows(line), [EXE, *ARGS])

    def test_local_tokens_have_the_prefix_and_never_start_with_a_hyphen(self):
        for _ in range(200):
            token = _new_token(other_tools.TOKEN_PREFIX)
            self.assertTrue(token.startswith("bcl_"))
            self.assertGreater(len(token), 40)
        self.assertFalse(_new_token().startswith("bcl_"), "the other connections' tokens have no prefix")

    def test_names_are_cleaned_and_checked(self):
        self.assertEqual(other_tools.clean_name("  Gemini \t CLI\x00 "), "Gemini CLI")
        self.assertEqual(other_tools.clean_name("그록 빌드"), "그록 빌드")
        for bad in ("", "   ", "\x01", "x" * 61):
            with self.subTest(bad=bad), self.assertRaises(Exception):
                other_tools.clean_name(bad)
        self.assertEqual(other_tools.clean_name("x" * 60), "x" * 60)


if __name__ == "__main__":
    unittest.main()
