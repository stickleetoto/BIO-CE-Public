# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Taking secrets and paths out of conversation text (design R2 stage C2, §4), in memory, before anything is kept.

A person's text (§4.1), in this order:

1. code blocks (between ``` or ~~~) and indented blocks (4 spaces or a tab) go;
2. the text is split into sentences (line breaks, ``. ! ?`` and their full-width forms);
3. a sentence with a secret ``detect_secrets`` knows is dropped whole;
4. so is one with a conversation pattern of §4.2 (an environment variable that holds a key, an HTTP credential
   header, a credential in an address, a service key prefix, an SSH key or certificate, a messenger bot token, a
   card number that passes the Luhn check, a phone or bank account number);
5. and one with a token of 24 or more ``[A-Za-z0-9+/_=-]`` that is not a path (on purpose wide: a sentence lost to
   it costs little, a git hash goes too);
6. the user's profile folder becomes ``%USERPROFILE%`` and other users' names ``<user>`` (``redact_profile_paths``);
7. a sentence that still names an absolute or network path is kept with the ``path`` flag (approved one by one);
8. an instruction aimed at an AI (``detect_injection``) is kept with the ``directive`` flag (approved only edited).

An e-mail address gives the ``sensitive`` flag. Dropped sentences are counted by kind only (``Cleaned.dropped``);
their text goes nowhere, not into an exception either.

**The AI's text** (R9, §4.4) is cleaned more strictly: a sentence with a path, an address (URL), inline code of
more than 20 characters, an instruction, or a table or file-list line is dropped instead of flagged; list items
after the fourth go; the excerpt is at most 300 characters, and under 12 it is nothing.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re

from bio_ce.memory_policy import _ABSOLUTE_PATH, _path_like, detect_injection, detect_secrets, redact_profile_paths

PATH, DIRECTIVE, SENSITIVE = "path", "directive", "sensitive"
EXCERPT = 300  # §4.4: the AI excerpt in all
SHORTEST = 12  # §4.4: shorter than this after cleaning is no excerpt

_FENCE = re.compile(r"(?ms)^[ \t]*(```|~~~).*?(?:^[ \t]*\1[^\n]*$|\Z)")
_INDENTED = re.compile(r"(?m)^(?: {4}|\t).*$")
_SENTENCE = re.compile(r"(?<=[.!?。！？])\s+|\n+")
_LONG_TOKEN = re.compile(r"[A-Za-z0-9+/_=-]{24,}")
_NUMBER_ONLY = re.compile(r"\d{1,3}[.)]")
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_URL = re.compile(r"(?i)\b(?:https?|ftp)://\S+|\bwww\.\S+")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_TABLE_OR_FILES = re.compile(r"^\s*(?:\|.*\||[-*+]\s+\S+\.(?:py|js|ts|md|json|toml|txt|ps1|cs|java|go|rs)\b)")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+•]|\d+[.)])\s+")
_KEY_NAME = r"[A-Za-z_][A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASS|PASSWORD|AUTH|CREDENTIAL)[A-Za-z0-9_]*"

# §4.2, in sanitize.py only (memory_policy's patterns stay as they are).
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("environment variable", re.compile(
        rf"(?i)(?:\b(?:export|set)\s+{_KEY_NAME}\s*=|\$env:{_KEY_NAME}\s*=|\b{_KEY_NAME}\s*=\s*\S)")),
    ("HTTP header", re.compile(r"(?i)\b(?:authorization|cookie|set-cookie|x-api-key)\s*:")),
    ("credential in an address", re.compile(
        r"(?i)[?&](?:token|key|sig|signature|code|access_token|api_key|x-amz-signature)=[^\s&]+")),
    ("service key", re.compile(r"\b(?:sk_live_|pk_live_|rk_live_|hf_|ntn_|secret_|glpat-|npm_)[A-Za-z0-9_-]{8,}"
                               r"|_authToken\s*=")),
    ("SSH key or certificate", re.compile(r"\bssh-(?:rsa|ed25519|dss|ecdsa)\s+AAAA|-----BEGIN CERTIFICATE-----")),
    ("bot token", re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b")),
    ("phone number", re.compile(r"(?<!\d)01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)")),
    ("bank account", re.compile(r"계좌[^\n]{0,15}?\d[\d-]{8,}\d")),
)
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


@dataclass(frozen=True, slots=True)
class Sentence:
    text: str
    flags: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Cleaned:
    sentences: tuple[Sentence, ...]
    dropped: Counter = field(default_factory=Counter)  # kind -> how many sentences, never their text

    @property
    def text(self) -> str:
        return " ".join(sentence.text for sentence in self.sentences)


def _luhn(digits: str) -> bool:
    total = 0
    for index, digit in enumerate(reversed(digits)):
        value = int(digit) * (2 if index % 2 else 1)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def _secret_kind(sentence: str) -> str | None:
    """Why a sentence must go whole (§4.1 steps 3-5), or None."""
    found = detect_secrets(sentence)
    if found:
        return found[0]
    for name, pattern in _PATTERNS:
        if pattern.search(sentence):
            return name
    for match in _CARD.finditer(sentence):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return "card number"
    for token in _LONG_TOKEN.findall(sentence):
        if not _path_like(token):
            return "long token"
    return None


def _sentences(text: str) -> list[str]:
    text = _FENCE.sub("\n", text)
    text = _INDENTED.sub("", text)
    parts = [part.strip() for part in _SENTENCE.split(text) if part and part.strip()]
    merged: list[str] = []
    for part in parts:  # a list number ("1.", "2)") belongs to the text after it
        if merged and _NUMBER_ONLY.fullmatch(merged[-1]):
            merged[-1] = f"{merged[-1]} {part}"
        else:
            merged.append(part)
    return merged


def clean_person(text: str, *, profile: str | None) -> Cleaned:
    kept: list[Sentence] = []
    dropped: Counter = Counter()
    for sentence in _sentences(text or ""):
        kind = _secret_kind(sentence)
        if kind is not None:
            dropped[kind] += 1
            continue
        sentence, _changed = redact_profile_paths(sentence, profile)
        flags = set()
        if _ABSOLUTE_PATH.search(re.sub(r"(?i)\b[A-Z]:([\\/])Users\1<user>", "", sentence)):
            flags.add(PATH)
        if detect_injection(sentence):
            flags.add(DIRECTIVE)
        if _EMAIL.search(sentence):
            flags.add(SENSITIVE)
        kept.append(Sentence(sentence, frozenset(flags)))
    return Cleaned(tuple(kept), dropped)


def clean_ai(text: str, *, profile: str | None) -> Cleaned:
    """The strict cleaning of an AI excerpt (§4.4)."""
    kept: list[Sentence] = []
    dropped: Counter = Counter()
    items = 0
    lines = []
    for line in _FENCE.sub("\n", text or "").splitlines():
        if _INDENTED.fullmatch(line):
            continue
        if _TABLE_OR_FILES.match(line):
            dropped["table or file list"] += 1
            continue
        if _LIST_ITEM.match(line):
            items += 1
            if items > 4:
                dropped["long list"] += 1
                continue
        lines.append(line)
    for sentence in _sentences("\n".join(lines)):
        kind = _secret_kind(sentence)
        if kind is None:
            sentence, _changed = redact_profile_paths(sentence, profile)
            if _ABSOLUTE_PATH.search(re.sub(r"(?i)\b[A-Z]:([\\/])Users\1<user>", "", sentence)):
                kind = "path"
            elif _URL.search(sentence):
                kind = "address"
            elif any(len(code) > 20 for code in _INLINE_CODE.findall(sentence)):
                kind = "inline code"
            elif detect_injection(sentence):
                kind = "instruction"
        if kind is not None:
            dropped[kind] += 1
            continue
        kept.append(Sentence(sentence))
    excerpt: list[Sentence] = []
    used = 0
    for sentence in kept:
        if used + len(sentence.text) > EXCERPT:
            break
        excerpt.append(sentence)
        used += len(sentence.text) + 1
    if used < SHORTEST:
        return Cleaned((), dropped)
    return Cleaned(tuple(excerpt), dropped)


__all__ = ["Cleaned", "DIRECTIVE", "EXCERPT", "PATH", "SENSITIVE", "SHORTEST", "Sentence", "clean_ai", "clean_person"]
