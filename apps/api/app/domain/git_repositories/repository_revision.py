# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Immutable identities of a repository revision and its validated Catalog set."""

import hashlib
import json
from collections.abc import Iterable


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode("ascii")).hexdigest()


def roots_digest(roots: tuple[str, ...]) -> str:
    return _digest(roots)


def manifest_digest(
    locator: str, commit: str, object_format: str, roots: tuple[str, ...],
    entries: Iterable[tuple[str, int, str]],
) -> str:
    # v1: single-file Catalogs have no required fragments. Hrefs remain inert.
    return _digest(
        ("single-file-catalog-v1", locator, object_format, commit, roots, sorted(entries))
    )

