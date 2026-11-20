# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Rules that find candidates in what a person typed (design R2 stage C3, §5.3-§5.5). No model is used.

Every sentence comes cleaned (``sanitize.clean_person``). The **common conditions** (§5.3): 12 to 300
characters, not a question (also casual Korean endings), not a greeting or a "yes" (``_TRIVIAL``), no one-off
marker ("이번만", "일단", "for now" …), not about the output in front of the user ("이건 별로야"), and not code or a
log (30% or more characters that are neither letters nor digits, or two file names). Then the first rule that
matches, in this order:

| rule | catches | category |
|---|---|---|
| R1 | 기억해 줘, 잊지 마, 적어 둬 / remember that, keep in mind | by its words (preference) |
| R2 | 앞으로·항상·절대 … ~해·~하지 마·~금지 / from now on, always, never, by default | preference (English: ``directive``) |
| R7 | 아니·ㄴㄴ·정정 … with an R3, R5 or R6 form | correction, only with a related memory |
| R4 | ~로 결정, ~하기로 했다, ~하는 걸로 / decided to, we'll go with | decision |
| R5 | 나는·저는 … ~야·~임·살아·다녀 / my name is, I live in | recurring_fact |
| R6 | 목표는·원칙은·우리는 … / the goal is, our rule is | project_goal |
| R3 | ~가 좋아·~는 별로야·안 씀·~만 써 / I prefer, I like, I hate | preference |
| R4b | ~로 가자·~하자·~하는 게 맞을듯·~가 낫겠다 (not an operational verb: test, commit, run …) | decision |

R8 (the same long sentence in two sessions) needs the repeats table and comes with it.

**R9** (§5.5), a short reply right after the AI's text: "2번", "ㅇㅇ", "go ahead" … (40 characters or fewer, not a
question; "ㄴㄴ", "잠깐", "둘 다" are no). R9a takes the numbered item the person chose; R9b (off unless asked
for, ``capture.r9b``) the AI's last proposal sentence and the one before it, never one about an operational verb.
Either is cleaned strictly (``sanitize.clean_ai``), is ``decision`` with ``evidence = user_confirmed`` and the
``ai_text`` flag, and quotes ``AI: «…» / 나: «…»``.

A sentence that nearly matched is not kept; only counted (``near_miss``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re
from typing import Callable, Iterable

from bio_ce.capture.sanitize import DIRECTIVE, Sentence, clean_ai
from bio_ce.importer import make_title
from bio_ce.memory_policy import _TRIVIAL

SHORTEST, LONGEST = 12, 300  # §5.3
KOREAN_SHORTEST = 4  # non-space characters of a sentence with Hangul (D-80)
_HANGUL = re.compile(r"[가-힣]")
REPLY_LONGEST = 40  # §5.5
QUOTE_LONGEST = 500  # §6
AI_TEXT = "ai_text"


@dataclass(frozen=True, slots=True)
class Found:
    rule_id: str
    category: str
    title: str
    content: str
    quote: str
    evidence: str = "user_stated"
    flags: frozenset[str] = frozenset()


@dataclass
class Extracted:
    found: list[Found] = field(default_factory=list)
    near_miss: Counter = field(default_factory=Counter)  # "rule.reason" -> how many, never the text


def _any(*words: str) -> str:
    return "(?:" + "|".join(words) + ")"


_QUESTION_END = re.compile(r"(?:\?|？|까|나|니|냐|지\?|는지|어때|뭐야|맞나|될까|되나)\s*[.!~ㅋㅎ]*$")
_ONE_OFF = re.compile(r"이번엔|이번만|지금은|일단|잠깐|오늘만|임시로|방금|위\s*코드"
                      r"|(?i:\bfor now\b|\bthis time\b|\bjust once\b|\btemporarily\b|\bthe code above\b)")
_THIS_OUTPUT = re.compile(r"^(?:이거|이건|저거|저건|그거|그건|방금\s*거|위에\s*거|이\s*코드|이\s*문장|그\s*함수)"
                          r"|(?i:^(?:this one|that function|the above)\b)")
_FILE_NAME = re.compile(r"\b[\w-]+\.(?:py|js|ts|tsx|md|json|toml|txt|ps1|cs|java|go|rs|yml|yaml|exe|sqlite3)\b")
_OPERATIONAL = re.compile(
    r"돌리|돌려|실행|테스트|커밋|푸시|빌드|설치|배포|재시작|확인|열어|열자|보자|봐|읽어|읽자|찾아|찾자|고치|고쳐|수정|지우|지워|삭제"
    r"|다시\s*하|(?i:\b(?:run|test|commit|push|build|install|deploy|restart|check|open|read|fix|delete|retry)\b)")

_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("R1", "preference", re.compile(
        r"기억해(?:\s*줘|\s*둬|\s*놔|라)?|잊지\s*마|메모해\s*둬|적어\s*둬|(?i:\bremember that\b|\bkeep in mind\b"
        r"|\bnote for later\b)")),
    ("R2", "preference", re.compile(
        _any("앞으로", "이제부터", "다음부터", "항상", "매번", "맨날", "절대", "반드시", "무조건", "기본적으로", "웬만하면")
        + r".*" + _any(r"해(?:라|줘)?(?=$|[\s.!~])", r"하지\s*마", "말고", "금지", r"써(?:라|줘)?(?=$|[\s.!~])",
                       r"쓰지\s*마", r"해야\s*(?:해|돼|함)")
        + r"|(?i:\bfrom now on\b|\balways\b|\bnever\b|\bby default\b|\bgoing forward\b)")),
    ("R4", "decision", re.compile(
        r"(?:으?로|를|을)?\s*(?:결정|확정)(?:했|함|이|$)|정했다|정함|하기로\s*(?:했|함|했어)|하는\s*걸로|로\s*간다"
        r"|는\s*빼기로|안\s*하기로|(?i:\bdecided to\b|\bwe'll go with\b|\blet's stick with\b)")),
    ("R5", "recurring_fact", re.compile(
        r"^(?:나는|난|내가|내\s|저는|제가|제\s).*(?:야|임|이야|입니다|이에요|예요|살아|살고\s*있|다녀|일해|하는\s*중)"
        r"[.!~]*$|(?i:\bmy name is\b|\bi am an?\b|\bi live in\b|\bi work at\b|\bi'm an?\b)")),
    ("R6", "project_goal", re.compile(
        r"(?:목표는|원칙은|규칙은|이\s*프로젝트는|우리는|여기선)|(?i:\bthe goal is\b|\bour rule is\b"
        r"|\bthis project uses\b)")),
    ("R3", "preference", re.compile(
        r"좋아(?:해)?|좋음|좋네|좋더라|취향|별로(?:야|임|다)?|좀\s*그래|싫어|싫음|극혐|편해|편함|불편해|불편함|낫다|나아|나음"
        r"|안\s*써|안\s*씀|만\s*써|만\s*씀|필요\s*없(?:어|음)|(?i:\bi prefer\b|\bi like\b|\bi hate\b|\bi usually\b"
        r"|\bi tend to\b)")),
    ("R4b", "decision", re.compile(
        r"로\s*가자|로\s*하자|부터\s*하자|는\s*빼자|나중에\s*하자|로\s*ㄱㄱ|하자[.!~]*$|맞을\s*듯|맞는\s*듯|맞겠다|낫겠다"
        r"|나을\s*듯|좋을\s*듯")),
)
_CORRECTION = re.compile(r"^(?:아니|ㄴㄴ|그게\s*아니라|정정|틀렸어|아님)[,.\s]")


def is_question(text: str) -> bool:
    stripped = text.strip()
    return bool(_QUESTION_END.search(stripped)) or stripped.startswith("왜")


def _long_enough(text: str) -> bool:
    """12 characters (§5.3), but Korean says more in fewer: a sentence with Hangul needs 4 non-space characters, so
    "탭은 안 씀" and "다크 모드는 별로야", R2's own C3 examples, count (decision D-80, 2026-11-21)."""
    if _HANGUL.search(text):
        return len(re.sub(r"\s", "", text)) >= KOREAN_SHORTEST
    return len(text) >= SHORTEST


def _code_like(text: str) -> bool:
    other = sum(1 for char in text if not (char.isalnum() or char.isspace()))
    return other >= 0.3 * max(1, len(text)) or len(_FILE_NAME.findall(text)) >= 2


def _common(text: str) -> str | None:
    """Why a sentence fails §5.3, or None."""
    if not _long_enough(text) or len(text) > LONGEST:
        return "length"
    if is_question(text):
        return "question"
    if _TRIVIAL.match(text):
        return "trivial"
    if _ONE_OFF.search(text):
        return "one_off"
    if _THIS_OUTPUT.search(text):
        return "this_output"
    if _code_like(text):
        return "code"
    return None


def match_rule(text: str, *, related: Callable[[str], bool] | None = None) -> tuple[str, str] | None:
    """(rule ID, category) of the first rule a sentence meets; R7 only when ``related`` finds a related memory."""
    if _CORRECTION.match(text):
        rest = _CORRECTION.sub("", text, count=1).strip()
        if any(rule_id in ("R3", "R5", "R6") and pattern.search(rest) for rule_id, _c, pattern in _RULES):
            return ("R7", "correction") if related is not None and related(text) else None
    for rule_id, category, pattern in _RULES:
        if pattern.search(text):
            if rule_id == "R4b" and _OPERATIONAL.search(text):
                return None
            if rule_id == "R6" and category == "project_goal":
                return rule_id, category
            return rule_id, category
    return None


def extract_person(sentences: Iterable[Sentence], *, related: Callable[[str], bool] | None = None) -> Extracted:
    """Candidates from one person's cleaned message (each sentence on its own)."""
    out = Extracted()
    for sentence in sentences:
        text = sentence.text
        reason = _common(text)
        hit = None
        if reason is None:
            hit = match_rule(text, related=related)
        if reason is not None:
            if match_rule(text) is not None:
                out.near_miss[f"common.{reason}"] += 1
            continue
        if hit is None:
            if _CORRECTION.match(text):
                out.near_miss["R7.no_related"] += 1
            elif _RULES[-1][2].search(text):
                out.near_miss["R4b.operational"] += 1
            continue
        rule_id, category = hit
        flags = set(sentence.flags)
        if rule_id == "R2" and re.search(r"[A-Za-z]{3}", text) and not re.search(r"[가-힣]", text):
            flags.add(DIRECTIVE)  # an English standing order reads like an instruction to an AI (§5.4)
        out.found.append(Found(rule_id, category, make_title(text), text, text[:QUOTE_LONGEST],
                               flags=frozenset(flags)))
    return out


# R9 ------------------------------------------------------------------------------------------------------------

_CHOICE = re.compile(r"^\s*(?:(\d{1,2})\s*번(?:으로|이요|요|이|으로\s*가자|으로\s*하자)?|([A-Ea-e])\s*안"
                     r"|(첫|두|세|네)\s*번째(?:\s*거)?|전자|후자|(?i:option\s*(\d{1,2})|the\s+(first|second|third)))")
_AGREE = re.compile(
    r"^\s*(?:ㅇㅇ|ㅇㅋ|ㅇㅈ|ㄱㄱ|응|어|웅|네|넵|그래|좋아|좋네|굿|콜|오키|오케이|가자|고고|진행해|진행하자|그렇게\s*(?:해|하자|가자)"
    r"|그걸로\s*(?:가자|하자)|그대로\s*가자|함\s*해보자|해보자|승인|동의|맞아"
    r"|(?i:ok(?:ay)?|yes|yep|sure|sounds good|lgtm|go ahead|do it|proceed))(?:$|[\s,.!~ㅋㅎ])")
_NOT_A_YES = re.compile(r"^\s*(?:ㄴㄴ|아니|잠깐|보류|둘\s*다|(?i:both|no\b|wait\b))")
_ORDINALS = {"첫": 1, "두": 2, "세": 3, "네": 4, "first": 1, "second": 2, "third": 3}
_ITEM = re.compile(r"(?m)^\s*(?:\(?(\d{1,2})[.)]|(\d{1,2})\s*번[.):]?|([A-E])\s*안[.):]?|(?i:option)\s*(\d{1,2})[.):]?)"
                   r"\s+(.+)$")
_PROPOSAL = re.compile(r"하시겠|권장|추천|제안|(?i:shall i|should i|do you want|would you like|i recommend|i suggest)")
_BEFORE_KKAYO = re.compile(r"([가-힣])까요")


def _proposes(sentence: str) -> bool:
    """§5.5: ~할까요, ~될까요, ~괜찮을까요, ~어떨까요 … (a syllable ending in ㄹ before 까요), or a recommendation."""
    if _PROPOSAL.search(sentence):
        return True
    return any((ord(char) - 0xAC00) % 28 == 8 for char in _BEFORE_KKAYO.findall(sentence))
_MARKDOWN = re.compile(r"[*_`#>]+")


def reply_kind(reply: str) -> str | None:
    """"choice", "agree", or None (not a short yes or choice)."""
    text = reply.strip()
    if not text or len(text) > REPLY_LONGEST or is_question(text) or _NOT_A_YES.match(text):
        return None
    if _CHOICE.match(text):
        return "choice"
    if _AGREE.match(text):
        return "agree"
    return None


def _chosen(reply: str) -> int | None:
    found = _CHOICE.match(reply.strip())
    if found is None:
        return None
    number, letter, ordinal, option, english = found.groups()
    if number or option:
        return int(number or option)
    if letter:
        return ord(letter.upper()) - ord("A") + 1
    if ordinal or english:
        return _ORDINALS[(ordinal or english).lower()]
    return {"전자": 1, "후자": 2}.get(found.group(0).strip())


def _items(ai_text: str) -> dict[int, str]:
    items: dict[int, str] = {}
    for match in _ITEM.finditer(ai_text):
        number, korean, letter, option, body = match.groups()
        index = int(number or korean or option) if (number or korean or option) else ord(letter) - ord("A") + 1
        items.setdefault(index, _MARKDOWN.sub("", body).strip())
    return items


def extract_reply(reply: str, ai_text: str | None, *, profile: str | None, r9b: bool = False) -> Extracted:
    """R9: a candidate from a short reply to the AI's text just before it (§5.5)."""
    out = Extracted()
    kind = reply_kind(reply)
    if kind is None or not ai_text:
        return out
    if kind == "choice":
        number = _chosen(reply)
        items = _items(ai_text)
        if len(items) < 2 or number not in items:
            out.near_miss["R9a.no_item"] += 1
            return out
        rule_id, excerpt = "R9a", items[number][:300]
    else:
        if not r9b:
            return out
        sentences = [part.strip() for part in re.split(r"(?<=[.!?。？])\s+|\n+", ai_text) if part.strip()]
        last = next((index for index in range(len(sentences) - 1, -1, -1) if _proposes(sentences[index])), None)
        if last is None:
            out.near_miss["R9b.no_proposal"] += 1
            return out
        if _OPERATIONAL.search(sentences[last]):
            out.near_miss["R9b.operational"] += 1
            return out
        rule_id, excerpt = "R9b", " ".join(sentences[max(0, last - 1): last + 1])[:300]
    cleaned = clean_ai(excerpt, profile=profile)
    if not cleaned.sentences:
        out.near_miss[f"{rule_id}.cleaned_away"] += 1
        return out
    content = cleaned.text
    quote = f"AI: «{content}» / 나: «{reply.strip()}»"[:QUOTE_LONGEST]
    out.found.append(Found(rule_id, "decision", make_title(content), content, quote, evidence="user_confirmed",
                           flags=frozenset({AI_TEXT})))
    return out


__all__ = ["AI_TEXT", "Extracted", "Found", "extract_person", "extract_reply", "is_question", "match_rule",
           "reply_kind"]
