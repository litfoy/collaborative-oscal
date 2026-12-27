# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Acquisition is test-injected only; no production filesystem or network transport."""

from pathlib import Path
from typing import Protocol

from app.application.git_repositories.repository_policy import RepositoryLimits


class AcquisitionTransport(Protocol):
    def acquire(
        self, locator: str, ref: str, repository: Path, limits: RepositoryLimits,
        deadline: float,
    ) -> str: ...

