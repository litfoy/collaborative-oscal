# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import os
import stat
from abc import ABC, abstractmethod
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from collaborative_oscal_oscal.repository_catalogs import governance_layout, is_governance_workspace

from app.application.git_adapter import AcquisitionError, GitAdapter
from app.application.repository_contracts import RepositoryError
from app.application.repository_validator import ValidatorService
from app.config import get_settings


class GitRepositoryService(ABC):
    def __init__(self, git: GitAdapter, validator: ValidatorService) -> None:
        self._git = git
        self._validator = validator

    @property
    @abstractmethod
    def kind(self) -> str: ...


class GovernanceRepositoryService(GitRepositoryService):
    """Internal bootstrap only; deliberately no remote, authoring or history API."""

    kind = "governance"

    def __init__(self, git: GitAdapter, validator: ValidatorService, root: Path | None) -> None:
        super().__init__(git, validator)
        self._root = root

    def initialize(self, tenant_id: UUID) -> None:
        if self._root is None:
            raise RepositoryError(
                503, "GOVERNANCE_NOT_CONFIGURED", "Governance storage is disabled."
            )
        unavailable = RepositoryError(
            503, "GOVERNANCE_UNAVAILABLE", "Governance storage is unavailable."
        )
        try:
            root = self._root
            if not root.is_absolute() or root.resolve(strict=True) != root:
                raise unavailable
            if not _private_dir(root):
                raise unavailable
            tenant = root / str(tenant_id)
            tenant.mkdir(mode=0o700, exist_ok=True)
            if not _private_dir(tenant):
                raise unavailable
            workspace = tenant / "governance"
            if not workspace.exists() and not workspace.is_symlink():
                # Stage beside the destination. A concurrent winner owns the nonempty directory.
                with TemporaryDirectory(prefix=".governance-", dir=tenant) as temporary:
                    candidate = Path(temporary)
                    self._git.initialize_governance(candidate)
                    for path, content in governance_layout().items():
                        target = candidate / path
                        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        target.write_bytes(content)
                    if not is_governance_workspace(candidate):
                        raise unavailable
                    try:
                        candidate.rename(workspace)
                    except OSError:
                        if not workspace.exists():
                            raise
            if not _private_dir(workspace) or not (
                is_governance_workspace(workspace) and self._git.is_governance_repository(workspace)
            ):
                raise unavailable
        except (OSError, AcquisitionError, RuntimeError):
            raise unavailable from None


def _private_dir(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0


def create_governance_repository_service() -> GovernanceRepositoryService:
    """Explicit internal bootstrap factory; never called by source configuration or browsing."""
    return GovernanceRepositoryService(
        GitAdapter(), ValidatorService(), get_settings().governance_repository_root,
    )


