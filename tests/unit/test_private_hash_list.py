# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The private-name hash list carries its own line count and a positive control (owner 2026-11-24, W1).

Release qualification reads it from the BIO_CE_PRIVATE_HASHES secret. Every run first scans the public canary
fixture with it and must find the canary; an empty or malformed list, a wrong line count, or a canary that is not
found fails the check instead of letting the scan pass unseen.
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packaging"))
import verify_release  # noqa: E402

CANARY = "bioce_boundary_canary_q7x2"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def hash_list(*lines: str, count: int | None = None) -> str:
    body = list(lines)
    header = f"# bio-ce private hashes v1 lines={len(body) if count is None else count}"
    return "\n".join([header, *body]) + "\n"


GOOD = hash_list(f"{sha(CANARY)} canary", sha("zorblax"), f"{sha('qwvz')} 4")


class HashListTests(unittest.TestCase):
    def test_the_canary_fixture_is_in_the_repository(self):
        self.assertIn(CANARY, (ROOT / verify_release.CANARY_FIXTURE).read_text(encoding="utf-8"))

    def test_a_good_list(self):
        whole, canary = verify_release.parse_private_hashes(GOOD)
        self.assertEqual(canary, sha(CANARY))
        self.assertEqual(whole, {sha("zorblax")}, "the canary is not a finding; n-character lines are the hook's")

    def test_a_bad_list_is_refused(self):
        cases = {
            "missing": None,
            "empty": "",
            "blank lines only": "\n\n",
            "no header": f"{sha(CANARY)} canary\n{sha('zorblax')}\n",
            "lines fewer than the header says": hash_list(f"{sha(CANARY)} canary", sha("zorblax"), count=3),
            "lines more than the header says": hash_list(f"{sha(CANARY)} canary", sha("zorblax"), count=1),
            "upper-case hash": hash_list(f"{sha(CANARY)} canary", sha("zorblax").upper()),
            "short hash": hash_list(f"{sha(CANARY)} canary", sha("zorblax")[:63]),
            "unknown mark": hash_list(f"{sha(CANARY)} canary", f"{sha('zorblax')} whole"),
            "no canary": hash_list(sha("zorblax")),
            "two canaries": hash_list(f"{sha(CANARY)} canary", f"{sha('zorblax')} canary"),
            "another header version": GOOD.replace(" v1 ", " v2 "),
        }
        for label, text in cases.items():
            with self.subTest(case=label):
                with self.assertRaises(verify_release.HashListError):
                    verify_release.parse_private_hashes(text)

    def test_the_self_test_finds_the_canary_in_the_fixture(self):
        result = verify_release.private_scan_self_test(ROOT, GOOD)
        self.assertEqual(result["check"]["result"], "PASS", result)
        self.assertEqual(result["hashes"], {sha("zorblax")})

    def test_the_self_test_fails_when_the_canary_is_not_found(self):
        cases = {
            "no list": (ROOT, None),
            "a canary hash that matches nothing": (ROOT, hash_list(f"{sha('not the canary')} canary", sha("x"))),
        }
        with tempfile.TemporaryDirectory(prefix="bio-ce-canary-") as scratch:
            fixture = Path(scratch) / verify_release.CANARY_FIXTURE
            fixture.parent.mkdir(parents=True)
            cases["fixture without the canary"] = (Path(scratch), GOOD)
            fixture.write_text("no identifier here\n", encoding="utf-8")
            missing = Path(scratch) / "missing"
            missing.mkdir()
            cases["no fixture"] = (missing, GOOD)
            for label, (repo, text) in cases.items():
                with self.subTest(case=label):
                    result = verify_release.private_scan_self_test(repo, text)
                    self.assertEqual(result["check"]["result"], "FAIL", result)
                    self.assertIsNone(result["hashes"], "a list that failed its self-test is not used as if it worked")

    def test_the_canary_is_never_reported_as_a_leak(self):
        whole, _canary = verify_release.parse_private_hashes(GOOD)
        self.assertEqual(verify_release.scan_bytes(CANARY.encode(), {}, whole), [])
        self.assertEqual(verify_release.scan_bytes(b"zorblax", {}, whole), ["private identifier (by hash)"])


if __name__ == "__main__":
    unittest.main()
