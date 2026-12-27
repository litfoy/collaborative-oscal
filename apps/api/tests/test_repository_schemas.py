# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from dataclasses import FrozenInstanceError

import pytest
from pydantic import ValidationError

from app.api.repository_schemas import RegisterSource, UpdateSource
from app.domain.git_repositories.repository import SourceChange, SourceRegistration
from tests.repository_fixtures import LOCATOR_A, REF


def test_registration_is_validated_and_crosses_the_boundary_as_an_immutable_value() -> None:
    payload = RegisterSource(name=" Team catalogs ", locator=LOCATOR_A,
                             ref=REF, roots=("scope",))
    value = payload.to_domain()
    assert type(value) is SourceRegistration
    assert value == SourceRegistration("Team catalogs", LOCATOR_A, REF, ("scope",))
    with pytest.raises(FrozenInstanceError):
        value.name = "Changed"  # type: ignore[misc]


def test_configuration_rejects_unknown_http_fields_and_invalid_version() -> None:
    with pytest.raises(ValidationError):
        UpdateSource(name="Team", ref=REF, roots=(".",), expected_version=0)
    with pytest.raises(ValidationError):
        UpdateSource(name="Team", ref=REF, roots=(".",), expected_version=1,
                     locator=LOCATOR_A)
    value = UpdateSource(name="Team", ref=REF, roots=(".",), expected_version=1).to_domain()
    assert type(value) is SourceChange
    assert value == SourceChange(1, "Team", REF, (".",))
