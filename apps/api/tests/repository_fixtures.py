# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from app.application.git_repositories.repository_policy import (
    RepositoryLimits,
    RepositoryPolicy,
    SourceApproval,
)

RAW_CATALOG = (Path(__file__).parent / "fixtures" / "oscal_catalog.json").read_bytes()
LOCATOR_A = "https://git.example.test/team-a/oscal.git"
LOCATOR_B = "https://git.example.test/team-b/oscal.git"
REF = "refs/heads/main"


def git(workspace: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(workspace), "-c", "core.hooksPath=/dev/null", *args],
        capture_output=True, check=True, timeout=10,
    )
    return result.stdout.decode().strip()


def init(workspace: Path) -> Path:
    workspace.mkdir()
    git(workspace, "init", "--quiet", "--template=", "--initial-branch=main")
    return workspace


def commit(workspace: Path, files: dict[str, bytes], *removed: str) -> str:
    for name in removed:
        (workspace / name).unlink()
    for name, content in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    git(workspace, "add", "--all")
    git(workspace, "-c", "user.name=Test Publisher", "-c", "user.email=publisher@example.test",
        "-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "Fixture update")
    return git(workspace, "rev-parse", REF)


class LocalGitTransport:
    """Explicit test injection. Never use request input as a local path or contact a network."""

    def __init__(self, fixtures: dict[str, Path]) -> None:
        self.fixtures = fixtures
        self.calls: list[tuple[str, str]] = []
        self.after_pin: Callable[[str], None] = lambda _: None

    def acquire(
        self, locator: str, ref: str, repository: Path, limits: RepositoryLimits, deadline: float,
    ) -> str:
        self.calls.append((locator, ref))
        upstream = self.fixtures[locator]
        local_ref = f"refs/remotes/origin/{ref.removeprefix('refs/heads/')}"
        git(repository, "-c", "protocol.file.allow=always", "-c", "maintenance.auto=0",
            "-c", "gc.auto=0", "fetch", "--no-tags", str(upstream),
            f"{ref}:{local_ref}")
        pin = git(repository, "rev-parse", "--verify", local_ref + "^{commit}")
        self.after_pin(pin)
        return pin


def limits(**changes: int) -> RepositoryLimits:
    defaults = {
        "seconds": 20, "concurrent": 2, "sources_per_tenant": 4, "objects": 128,
        "files": 32, "tree_depth": 12, "file_bytes": 131072, "tree_bytes": 524288,
        "transfer_bytes": 524288, "tenant_bytes": 262144,
    }
    return RepositoryLimits.model_validate(defaults | changes)


def policy(*tenant_ids: UUID, **limit_changes: int) -> RepositoryPolicy:
    return RepositoryPolicy(version="test-v1", sources=tuple(
        SourceApproval(tenant_id=tenant_id, locator=locator, roots=(".",))
        for tenant_id in tenant_ids for locator in (LOCATOR_A, LOCATOR_B)
    ), limits=limits(**limit_changes))
