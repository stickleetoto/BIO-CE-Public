# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Rule-based Korean word stems for search and for the duplicate checks (no dictionary, no model).

Korean glues particles and endings onto words: "자전거를", "자전거는", and "자전거" are one word to a reader but three
to a lexical index or a character comparison. ``stem`` takes the usual particles and endings off one word:

    stem("자전거를") == "자전거"      stem("선호한다") == "선호"      stem("탄다") == "타"
    stem("고양이를") == "고양"        stem("고양이") == "고양"         (consistently, if not grammatically)

It never shortens a word below two syllables (so "회의" stays "회의") except for a verb stem ("탄다" → "타"), and it
leaves anything that is not Hangul alone. Being rule-based it is sometimes wrong; it only has to treat the same word
the same way in two texts.
"""

from __future__ import annotations

import re
import unicodedata

_HANGUL = re.compile(r"^[가-힣]+$")

# Particles, longest first. One- and two-syllable particles come off only while two syllables stay.
_PARTICLES = tuple(sorted((
    "에서는", "에게서", "으로는", "으로도", "이라고", "에서도", "까지는", "부터는", "한테는", "이랑은", "에게는",
    "에서", "에게", "한테", "께서", "으로", "이랑", "하고", "까지", "부터", "마다", "처럼", "보다", "만큼", "밖에",
    "이나", "이란", "이든", "에는", "에도", "와는", "과는", "라고", "이라", "로는", "로도", "이야", "이고", "이며",
    "은", "는", "이", "가", "을", "를", "에", "의", "도", "만", "로", "와", "과", "랑", "엔", "요", "야", "씩",
), key=len, reverse=True))

# Endings of 하다 verbs and adjectives: everything from 하/해/했/한/할/합/함 on ("선호한다", "출근해", "공부하고").
_HA = re.compile(r"^(?P<stem>[가-힣]{2,}?)(?:하|해|했|한|할|합|함|하게|하지)[가-힣]*$")
# Polite and plain endings of other verbs, longest first ("먹습니다", "먹는다", "있어요", "있다").
_ENDINGS = tuple(sorted((
    "습니다", "었습니다", "았습니다", "는다", "어요", "아요", "었다", "았다", "었어", "았어", "고", "다", "어", "아",
    "지", "네", "죠", "요", "음", "니까", "는데", "거든", "어서", "아서", "면", "으면",
), key=len, reverse=True))

_BASE, _FINAL_COUNT, _N, _B = 0xAC00, 28, 4, 17  # final consonants ㄴ (4) and ㅂ (17)


def _final(syllable: str) -> int:
    return (ord(syllable) - _BASE) % _FINAL_COUNT


def _drop_final(syllable: str) -> str:
    return chr(ord(syllable) - _final(syllable))


def _verb(word: str) -> str | None:
    """"탄다" → "타", "간다" → "가", "탑니다" → "타", "먹는다" → "먹": the ㄴ/ㅂ glued onto the stem's last syllable."""
    if len(word) >= 3 and word.endswith("는다"):
        return word[:-2]
    if len(word) >= 2 and word.endswith("다") and _final(word[-2]) == _N:
        return word[:-2] + _drop_final(word[-2])
    if len(word) >= 3 and word.endswith("니다") and _final(word[-3]) == _B:
        return word[:-3] + _drop_final(word[-3])
    return None


def stem(word: str) -> str:
    word = unicodedata.normalize("NFC", word)
    if not _HANGUL.match(word):
        return word
    match = _HA.match(word)
    if match is not None:
        return match.group("stem")
    verb = _verb(word)
    if verb is not None:
        return verb
    for _ in range(2):
        for particle in _PARTICLES:
            if word.endswith(particle) and len(word) - len(particle) >= 2:
                word = word[: -len(particle)]
                break
        else:
            break
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 2:
            return word[: -len(ending)]
    return word


# Words that only say who: the user, "I", "we". Dropped from the duplicate checks ("사용자는 …" = "나 …").
SUBJECTS = frozenset({"사용자", "나", "내", "내가", "저", "제", "제가", "저는", "나는", "우리", "우리는", "저희", "팀은"})


__all__ = ["SUBJECTS", "stem"]
