# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Logical assignment identity and difference rules (ADR 0029 6 D1; milestone 29.1c3)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.domain.implementations import (
    DuplicateResponsibility,
    Responsibility,
    ResponsibilityKind,
    diff_responsibilities,
    ensure_unique_responsibilities,
)

USER = uuid4()
OTHER = uuid4()
OWNER = Responsibility(ResponsibilityKind.ACCOUNTABLE, USER, "Owner")
TEAM = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
OPERATOR = Responsibility(ResponsibilityKind.RESPONSIBLE, OTHER, "Operator")


def test_identical_request_in_another_order_is_not_a_change() -> None:
    changes = diff_responsibilities([("a", OWNER), ("b", TEAM)], [TEAM, OWNER])
    assert changes.retained == ("a", "b")
    assert changes.removed == ()
    assert changes.added == ()
    assert not changes.changed


def test_missing_assignments_are_removed_and_new_ones_added_in_request_order() -> None:
    renamed = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Platform team")
    changes = diff_responsibilities([("a", OWNER), ("b", TEAM)], [OPERATOR, OWNER, renamed])
    assert changes.retained == ("a",)
    assert changes.removed == ("b",)
    assert changes.added == (OPERATOR, renamed)
    assert changes.changed


@pytest.mark.parametrize(
    "changed",
    [
        Responsibility(ResponsibilityKind.RESPONSIBLE, USER, "Owner"),
        Responsibility(ResponsibilityKind.ACCOUNTABLE, OTHER, "Owner"),
        Responsibility(ResponsibilityKind.ACCOUNTABLE, None, "Owner"),
        Responsibility(ResponsibilityKind.ACCOUNTABLE, USER, "Owner "),
    ],
)
def test_any_attribute_change_is_a_removal_plus_a_new_assignment(changed: Responsibility) -> None:
    changes = diff_responsibilities([("a", OWNER)], [changed])
    assert (changes.retained, changes.removed, changes.added) == ((), ("a",), (changed,))


def test_clearing_all_assignments_removes_each_one() -> None:
    changes = diff_responsibilities([("a", OWNER), ("b", TEAM)], [])
    assert (changes.retained, changes.removed, changes.added) == ((), ("a", "b"), ())


@pytest.mark.parametrize("duplicate", [OWNER, TEAM])
def test_duplicate_requested_assignments_are_rejected_not_deduplicated(
    duplicate: Responsibility,
) -> None:
    with pytest.raises(DuplicateResponsibility):
        ensure_unique_responsibilities([duplicate, OPERATOR, duplicate])
    with pytest.raises(DuplicateResponsibility):
        diff_responsibilities([], [duplicate, duplicate])


def test_duplicate_active_assignments_are_rejected() -> None:
    with pytest.raises(DuplicateResponsibility):
        diff_responsibilities([("a", TEAM), ("b", TEAM)], [TEAM])
