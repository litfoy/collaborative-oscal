# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Validated Technical Repository HTTP inputs; never pass transport models to domain code."""

from typing import Annotated
from unicodedata import category

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.application.git_repositories.repository_policy import (
    approved_roots,
    branch_ref,
    https_locator,
)
from app.domain.git_repositories.repository import SourceChange, SourceRegistration

Version = Annotated[int, Field(ge=1, le=2_147_483_647, strict=True)]


class SourceConfiguration(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    ref: str
    roots: tuple[str, ...]

    _ref = field_validator("ref")(branch_ref)
    _roots = field_validator("roots")(approved_roots)

    @field_validator("name")
    @classmethod
    def check_name(cls, value: str) -> str:
        if any(category(character).startswith("C") for character in value):
            raise ValueError("Repository names must not contain control characters.")
        return value


class RegisterSource(SourceConfiguration):
    locator: str

    _locator = field_validator("locator")(https_locator)

    def to_domain(self) -> SourceRegistration:
        return SourceRegistration(self.name, self.locator, self.ref, self.roots)


class UpdateSource(SourceConfiguration):
    expected_version: Version

    def to_domain(self) -> SourceChange:
        return SourceChange(self.expected_version, self.name, self.ref, self.roots)
