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

from functools import lru_cache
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

_CLEAR = frozenset("을를은는에")  # one-syllable particles that rarely end a two-syllable word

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


_MIXED = re.compile(r"^(?P<head>[0-9a-z]+)(?P<tail>[가-힣]+)$")
_VOWELS, _HIEUT = 21, 18  # vowel count; the initial ㅎ
# Casual endings fused into the stem's last vowel: 써 = 쓰+어, 줘 = 주+어, 봐 = 보+아, 마셔 = 마시+어, 해 = 하+여.
_FUSED = {14: 13, 9: 8, 6: 20}  # ㅝ→ㅜ, ㅘ→ㅗ, ㅕ→ㅣ
_EU, _EO, _AE, _A, _SSANG_SIOT = 18, 4, 1, 0, 10


def _parts(syllable: str) -> tuple[int, int, int]:
    code = ord(syllable) - _BASE
    return code // (_VOWELS * _FINAL_COUNT), (code // _FINAL_COUNT) % _VOWELS, code % _FINAL_COUNT


def _join(initial: int, vowel: int, final: int = 0) -> str:
    return chr(_BASE + (initial * _VOWELS + vowel) * _FINAL_COUNT + final)


def _unfuse(word: str) -> str:
    initial, vowel, final = _parts(word[-1])
    if final:
        return word
    if vowel in _FUSED:
        return word[:-1] + _join(initial, _FUSED[vowel])
    if vowel == _EO and initial == _SSANG_SIOT:  # 써 → 쓰
        return word[:-1] + _join(initial, _EU)
    if vowel == _AE and initial == _HIEUT:  # 해 → 하
        return word[:-1] + _join(initial, _A)
    return word


# Two-syllable predicates: the ending comes off even though one syllable stays ("있어" → "있", "타고" → "타").
_SHORT_ENDINGS_AFTER_FINAL = ("어", "아", "다")
_SHORT_ENDINGS = ("지", "고")


def _short_predicate(word: str) -> str:
    if len(word) == 2 and (word[1] in _SHORT_ENDINGS or
                           (word[1] in _SHORT_ENDINGS_AFTER_FINAL and _final(word[0]))):
        return word[0]
    return word


def search_prefixes(word: str) -> tuple[str, ...]:
    """Prefixes to search ``word`` by: its stem and the word without its particles, when either is a plain prefix
    of the word as typed and two syllables or more ("자전거를" → "자전거", "선호한다" → "선호"); otherwise the word
    itself ("영어" → "영어", which finds "영어로"). Never a stem whose last syllable was changed ("마셔" → "마시",
    "사과" → "사고"): those would find other words."""
    word = unicodedata.normalize("NFC", word)
    if not _HANGUL.match(word):
        return ()
    found = []
    for base in (stem(word), _particles_off(word)):
        if len(base) >= 2 and word.startswith(base) and base not in found:
            found.append(base)
    return tuple(found) or ((word,) if len(word) >= 2 else ())


def _particles_off(word: str) -> str:
    for _ in range(2):
        for particle in _PARTICLES:
            if word.endswith(particle) and len(word) - len(particle) >= 2:
                word = word[: -len(particle)]
                break
        else:
            break
    return word


def _hangul_stem(word: str) -> str:
    match = _HA.match(word)
    if match is not None:
        return _short_predicate(match.group("stem"))  # "좋아한다" → "좋아" → "좋", the same as "좋아" → "좋"
    verb = _verb(word)
    if verb is not None:
        return verb
    for _ in range(2):
        for particle in _PARTICLES:
            # Two-syllable particles ("보다", "마다") and the clear one-syllable ones ("칸을", "물은") may leave one.
            keep = 1 if len(particle) >= 2 or particle in _CLEAR else 2
            if word.endswith(particle) and len(word) - len(particle) >= keep:
                word = word[: -len(particle)]
                break
        else:
            break
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 2:
            return word[: -len(ending)]
    word = _short_predicate(word)
    if word == "않":
        return "안"  # "마시지 않는다" and "안 마셔" both say no
    if word in ("했", "한", "할", "함", "합"):
        return "하"
    return _unfuse(word)


@lru_cache(maxsize=65536)
def stem(word: str) -> str:
    word = unicodedata.normalize("NFC", word)
    if _HANGUL.match(word):
        return _hangul_stem(word)
    mixed = _MIXED.match(word)
    if mixed is not None:  # "10시에" → "10시", "pr은" → "pr": one particle off the Korean end
        head, tail = mixed.group("head"), mixed.group("tail")
        for particle in _PARTICLES:
            if tail.endswith(particle):
                return head + tail[: -len(particle)]
    return word


# Words that only say who: the user, "I", "we". Dropped from the duplicate checks ("사용자는 …" = "나 …").
SUBJECTS = frozenset({"사용자", "나", "내", "내가", "저", "제", "제가", "저는", "나는", "우리", "우리는", "저희", "팀은"})


__all__ = ["SUBJECTS", "search_prefixes", "stem"]
