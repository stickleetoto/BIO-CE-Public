# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Display-only data and separate user-input contracts for a volatile batch review.

These are local interfaces. Implementing a trusted renderer, authenticating the origin of
an action and deciding how peers establish trust are outside this module.
"""

from dataclasses import dataclass
import json
import math
from typing import Protocol

from bio_ce.project_state import Change, Item, ProjectState, changes
from bio_ce.state_drafts import Decision, Review, Unavailable


def _visible(text: str) -> str:
    """Keep ordinary text legible. The separate ASCII view disambiguates literal markers."""
    def reveal(char: str) -> str:
        code = ord(char)
        if (code in (0x034F, 0x115F, 0x1160, 0x180F, 0x2028, 0x2029, 0x3164, 0xFFA0)
                or 0x180B <= code <= 0x180D or 0xFE00 <= code <= 0xFE0F
                or 0xE0100 <= code <= 0xE01EF):
            return f"[U+{code:04X}]"
        return char

    return "".join(map(reveal, text))


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Page:
    """One render generation. No callback, ticket, credentials or authority to act."""

    space: str
    base_revision: str | None
    generation: int
    deadline: float
    before: ProjectState | None
    proposed: ProjectState
    diff: tuple[Change, ...]
    payload: bytes
    withdrawn: bool = False

    def attention(self) -> tuple[tuple[str, str, tuple[str, ...]], ...]:
        """Display-only change labels. Changing an origin cannot hide its old label."""
        result = []
        for change in self.diff:
            tags = ["deletion"] if change.after is None else []
            for value in (change.before, change.after):
                if isinstance(value, Item):
                    if value.kind in ("purpose", "decision", "constraint"):
                        tags.append(value.kind)
                    if value.origin in ("assessment", "proposal"):
                        tags.append(value.origin)
            if tags:
                result.append((change.section, change.key, tuple(dict.fromkeys(tags))))
        return tuple(result)

    def plain_text(self) -> str:
        """Readable snapshots plus an ASCII view for inspecting code points and whitespace.

        A trusted surface must show complete, inert text and distinguish data from UI.
        Never hand these strings to an HTML interpreter, shell or navigation handler.
        """
        before = self.before.encode().decode("utf-8") if self.before is not None else "null"
        if self.withdrawn:
            before = ("The previous state was withdrawn. Approve a fresh state without restoring it. / "
                      "기존 상태는 철회됐습니다. 이전 판을 복구하지 않고 새 상태를 승인합니다.")
        elif self.before is None and self.base_revision is not None:
            before = ("The previous state is hidden. Approval replaces the entire state. / "
                      "이전 상태의 내용이 숨겨져 있습니다. 승인하면 전체 상태를 교체합니다.")
        after = self.payload.decode("utf-8")
        header = json.dumps({"space": self.space, "base": self.base_revision,
                             "generation": self.generation}, ensure_ascii=True)
        text = "\n".join((header, "Before", _visible(before), "After", _visible(after), "Escaped before",
                          json.dumps(before, ensure_ascii=True), "Escaped after",
                          json.dumps(after, ensure_ascii=True)))
        # JSON escape the display copy only. Render it as inert text even
        # when the literal proposal happens to resemble executable markup.
        return text.translate({ord("<"): r"\u003c", ord(">"): r"\u003e", ord("&"): r"\u0026"})


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class Rendered:
    page: Page
    payload: bytes
    complete: bool


@dataclass(frozen=True, slots=True, repr=False)
class Gesture:
    rendered: Rendered
    choice: Decision


class Surface(Protocol):
    """Display data only. Clear all transient copies on invalidation, even mid-render."""

    def render(self, page: Page) -> Rendered: ...
    def clear(self, page: Page) -> None: ...


class UserInput(Protocol):
    """Only a distinct trusted input source may consume an explicit action for this render."""

    def take(self, rendered: Rendered) -> Gesture: ...
    def discard(self, page: Page) -> None: ...


def project_page(review: Review, before: ProjectState | None, deadline: float) -> Page:
    """Derive exactly one complete comparison from an already authorized review."""
    if (not math.isfinite(deadline) or not math.isfinite(review.deadline) or deadline > review.deadline
            or type(review.filtered) is not bool or type(review.withdrawn) is not bool
            or (review.withdrawn and not review.filtered)
            or review.filtered != (before is None and review.base_revision is not None)
            or (before is not None and review.base_revision is None)
            or (review.base_revision is not None and
                (type(review.base_revision) is not str or not review.base_revision))
            or (before is not None and before.space != review.binding.space)
            or review.binding.space != review.proposed.space
            or changes(before, review.proposed) != review.diff):
        raise Unavailable()
    return Page(review.binding.space, review.base_revision, review.generation, deadline, before,
                review.proposed, review.diff, review.proposed.encode(), withdrawn=review.withdrawn)


def require_complete(page: Page, value: object) -> Rendered:
    """Copies and stale render generations cannot supply an in-process receipt."""
    if (type(value) is not Rendered or value.page is not page or value.complete is not True
            or type(value.payload) is not bytes or value.payload != page.payload
            or page.payload != page.proposed.encode()):
        raise Unavailable()
    return value


def confirm_action(rendered: Rendered, value: object) -> Decision:
    require_complete(rendered.page, rendered)
    if (type(value) is not Gesture or value.rendered is not rendered
            or type(value.choice) is not Decision):
        raise Unavailable()
    return value.choice
