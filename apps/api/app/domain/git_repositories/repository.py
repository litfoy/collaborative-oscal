# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Validated repository settings after crossing the HTTP boundary."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SourceRegistration:
    name: str
    locator: str
    ref: str
    roots: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class SourceChange:
    expected_version: int
    name: str
    ref: str
    roots: tuple[str, ...]
