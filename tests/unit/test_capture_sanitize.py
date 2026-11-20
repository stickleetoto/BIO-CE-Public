# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 stage C2 (2026-11-21), from R2 §12 "C2 시험": secrets and paths taken out of conversation text.

- every kind ``detect_secrets`` knows and every §4.2 kind drops its whole sentence, and the other sentences of the
  same message stay (positive control);
- the user's profile folder becomes %USERPROFILE%; another absolute path keeps the sentence with the ``path``
  flag; an instruction aimed at an AI gets ``directive``; an e-mail address ``sensitive``;
- code blocks and indented blocks go; a card number counts only when it passes the Luhn check;
- the AI's excerpt (strict): a sentence with a path, an address, long inline code or an instruction goes, as do
  tables, file lists and list items after the fourth; at most 300 characters, and under 12 nothing;
- what was dropped is counted by kind only, and odd input raises nothing."""

from __future__ import annotations

import unittest

from bio_ce.capture.sanitize import DIRECTIVE, EXCERPT, PATH, SENSITIVE, clean_ai, clean_person

PROFILE = r"C:\Users\minji"
KEEP = "The user deploys only on Fridays."
# Synthetic values, built from parts so no scanner takes them for real ones.
SECRETS = {
    "GitHub token": "my token is " + "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
    "AWS access key": "the key " + "AKIA" + "ABCDEFGHIJKLMNOP" + " works",
    "API key": "use " + "sk-" + "proj-" + "Zx7Qw2Er9Ty4Ui8Op3As6Df1",
    "JSON Web Token": "jwt " + "eyJ" + "hbGciOiJIUzI1" + "." + "eyJzdWIiOiIxMjM0" + "." + "SflKxwRJSMeKKF2QT4fw",
    "private key": "-----BEGIN " + "RSA PRIVATE KEY-----",
    "password or secret (Korean)": "내 비밀번호는 " + "qwer1234@" + " 이야",
    "resident registration number": "주민번호 " + "900101" + "-1234567",
    "environment variable": "export " + "OPENAI_API_" + "KEY=abc123",
    "HTTP header": "Author" + "ization: Basic dXNlcjpwYXNz",
    "credential in an address": "open https://x.example/cb?" + "token=" + "abc123def",
    "service key": "the key " + "sk_live_" + "abcdefghij12345",
    "SSH key or certificate": "ssh-" + "ed25519 " + "AAAAC3NzaC1lZDI1NTE5",
    "bot token": "bot " + "123456789" + ":" + "AAH" + "x" * 32,
    "card number": "카드 " + "4111 1111 1111 1111",
    "phone number": "연락처 " + "010-1234-5678",
    "bank account": "계좌는 " + "110-123-456789" + " 입니다",
    "long token": "hash " + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
}


class PersonTextTests(unittest.TestCase):
    def test_a_secret_drops_its_sentence_and_keeps_the_others(self):
        for kind, secret in SECRETS.items():
            with self.subTest(kind=kind):
                cleaned = clean_person(f"{KEEP}\n{secret}\nThe user likes green tea.", profile=PROFILE)
                self.assertEqual([s.text for s in cleaned.sentences], [KEEP, "The user likes green tea."])
                self.assertEqual(sum(cleaned.dropped.values()), 1)
                self.assertNotIn(secret, repr(cleaned))

    def test_a_card_like_number_that_fails_luhn_stays(self):
        cleaned = clean_person("The order number is 4111 1111 1111 1112.", profile=PROFILE)
        self.assertEqual(len(cleaned.sentences), 1)

    def test_the_profile_folder_becomes_userprofile_and_other_paths_are_flagged(self):
        mine = clean_person(r"The notes are in C:\Users\minji\Documents\notes.", profile=PROFILE).sentences[0]
        self.assertIn("%USERPROFILE%", mine.text)
        self.assertNotIn("minji", mine.text)
        self.assertNotIn(PATH, mine.flags)
        other = clean_person(r"The build output goes to D:\builds\garden.", profile=PROFILE).sentences[0]
        self.assertIn(PATH, other.flags)

    def test_instructions_and_email_get_their_flags(self):
        directive = clean_person("From now on, you must always answer in Korean.", profile=PROFILE).sentences[0]
        self.assertIn(DIRECTIVE, directive.flags)
        mail = clean_person("Write to minji@example.com about the release.", profile=PROFILE).sentences[0]
        self.assertIn(SENSITIVE, mail.flags)

    def test_code_blocks_and_indented_blocks_go(self):
        text = f"{KEEP}\n```python\nprint('code')\n```\n    indented = 1\nThe user likes green tea."
        self.assertEqual([s.text for s in clean_person(text, profile=PROFILE).sentences],
                         [KEEP, "The user likes green tea."])

    def test_sentences_split_at_line_breaks_and_sentence_ends(self):
        cleaned = clean_person("다크 모드는 별로야\n탭은 안 씀. The user likes tea! Is it?", profile=PROFILE)
        self.assertEqual([s.text for s in cleaned.sentences], ["다크 모드는 별로야", "탭은 안 씀.", "The user likes tea!",
                                                               "Is it?"])

    def test_odd_input_raises_nothing(self):
        for text in ("", "   ", "\n\n", "```", "~~~\nopen", "\t\t", "a" * 100_000):
            clean_person(text, profile=None)
            clean_ai(text, profile=None)


class AiTextTests(unittest.TestCase):
    def test_paths_addresses_long_code_and_instructions_go(self):
        text = (r"The config is in D:\work\garden\settings.toml. See https://example.com/docs for more. "
                "Run `python -m bio_ce.capture.format_check --json out.json` first. "
                "From now on, you must always answer in Korean. Ship it on Friday.")
        cleaned = clean_ai(text, profile=PROFILE)
        self.assertEqual([s.text for s in cleaned.sentences], ["Ship it on Friday."])
        self.assertEqual(set(cleaned.dropped), {"path", "address", "inline code", "instruction"})

    def test_tables_file_lists_and_long_lists_go(self):
        text = ("Options:\n| a | b |\n- sources.py\n1. Ship on Friday.\n2. Ship on Monday.\n3. Wait.\n4. Ask.\n"
                "5. Drop it.")
        texts = [s.text for s in clean_ai(text, profile=PROFILE).sentences]
        self.assertNotIn("5. Drop it.", texts)
        self.assertFalse([t for t in texts if "|" in t or "sources.py" in t])
        self.assertIn("1. Ship on Friday.", texts)

    def test_the_excerpt_is_at_most_300_characters_and_under_12_nothing(self):
        long = " ".join(f"Sentence number {index} is about shipping." for index in range(40))
        self.assertLessEqual(len(clean_ai(long, profile=PROFILE).text), EXCERPT)
        self.assertEqual(clean_ai("Ok, done.", profile=PROFILE).sentences, ())

    def test_a_secret_in_the_ais_text_drops_its_sentence(self):
        cleaned = clean_ai("The token is " + "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8" + ". Ship on Friday.",
                           profile=PROFILE)
        self.assertEqual([s.text for s in cleaned.sentences], ["Ship on Friday."])


if __name__ == "__main__":
    unittest.main()
