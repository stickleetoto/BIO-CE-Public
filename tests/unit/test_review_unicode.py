# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Presentation must distinguish invisible code points without changing the saved data."""

from dataclasses import replace

import pytest

from bio_ce.handoff_review import project_page
from bio_ce.project_state import changes

from .test_handoff_review import NEW, NOTE, OLD, REVIEW


@pytest.mark.parametrize("char", ["\u2028", "\u2029", "\u3164", "\u115f", "\u1160",
                                 "\uffa0", "\ufe0f", "\U000e0100", "\u034f", "\u180b"])
def test_nonprinting_changes_are_identifiable_in_both_snapshots(char):
    old = replace(OLD, items=(replace(NOTE, body=f"previous{char}text"),))
    new = replace(NEW, items=(replace(NOTE, body=f"current{char}text"),))
    page = project_page(replace(REVIEW, proposed=new, diff=changes(old, new)), old, 900)
    text = page.plain_text()
    marker = f"U+{ord(char):04X}"
    assert marker in text and char not in text
    assert text.count(marker) >= 2
    assert page.payload == new.encode() and char.encode() in page.payload
    assert page.before.encode() == old.encode()


def test_literal_marker_is_distinguishable_from_the_character_it_names():
    views = []
    for value in ("\u3164", "U+3164", r"\u3164"):
        new = replace(NEW, items=(replace(NOTE, body=f"left{value}right"),))
        page = project_page(replace(REVIEW, proposed=new, diff=changes(OLD, new)), OLD, 900)
        views.append(page.plain_text())
    assert len(set(views)) == len(views)
