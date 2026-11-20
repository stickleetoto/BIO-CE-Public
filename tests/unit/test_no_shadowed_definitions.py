# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""No module defines the same top-level function or class twice (1-B audit, 2026-11-21).

``host_hooks`` had two ``_write_json``: the later one (the hook settings writer, a fixed temporary name) silently
replaced the earlier one (the Stop count writer, a temporary file per process and a retried rename), so the count
writes failed while a reader held the file. Python allows this without a word; this test does not."""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path
import unittest

SRC = Path(__file__).resolve().parents[2] / "src" / "bio_ce"


class NoShadowedDefinitionsTests(unittest.TestCase):
    def test_every_top_level_function_and_class_name_is_defined_once(self):
        doubles = []
        for path in sorted(SRC.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            names = Counter(node.name for node in tree.body
                            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)))
            doubles += [f"{path.relative_to(SRC)}: {name}" for name, count in names.items() if count > 1]
        self.assertEqual(doubles, [])


if __name__ == "__main__":
    unittest.main()
