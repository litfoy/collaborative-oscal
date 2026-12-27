

# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Server-owned Technical Repository clone lifecycle; no client filesystem paths."""

import fcntl
import json
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID

from app.infrastructure.git.git_adapter import AcquisitionError, _git


def private(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and info.st_mode & 0o077 == 0


class GitWorkspace:
    def __init__(self, root: Path | None) -> None:
        self.root = root

    def _path(self, tenant: UUID, source: UUID, *, create: bool) -> Path:
        if self.root is None or not self.root.is_absolute():
            raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
        try:
            if self.root.resolve(strict=True) != self.root or not private(self.root):
                raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            tenant_dir = self.root / str(tenant)
            technical = tenant_dir / "technical"
            for directory in (tenant_dir, technical):
                if create:
                    directory.mkdir(mode=0o700, exist_ok=True)
                if not private(directory):
                    raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            workspace = technical / str(source)
            if create:
                workspace.mkdir(mode=0o700, exist_ok=True)
            if not private(workspace):
                raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            return workspace
        except OSError:
            raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE") from None

    @contextmanager
    def locked(self, tenant: UUID, source: UUID, locator: str, *, create: bool,
               deadline: float | None = None) -> Iterator[Path]:
        workspace = self._path(tenant, source, create=create)
        lock = workspace.parent / f".{source}.lock"
        try:
            fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        except OSError:
            raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE") from None
        try:
            info = os.fstat(fd)
            if (info.st_uid != os.geteuid() or info.st_nlink != 1
                or info.st_mode & 0o077):
                raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            wait_until = deadline if deadline is not None else monotonic() + 10
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if monotonic() >= wait_until:
                        raise AcquisitionError("ACQUISITION_TIMEOUT") from None
                    sleep(min(0.05, max(0, wait_until - monotonic())))
            operation_deadline = min(wait_until, monotonic() + 10)
            if create and not (workspace / ".git").exists():
                if any(workspace.iterdir()):
                    raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
                _git(workspace, ["init", "--quiet", "--template=", "--initial-branch=main"],
                     operation_deadline, 0)
                (workspace / ".git").chmod(0o700)
                _git(workspace, ["config", "remote.origin.url", locator], operation_deadline, 0)
            if (workspace / ".git").is_symlink() or not private(workspace / ".git"):
                raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            observed_origin = _git(workspace, ["remote", "get-url", "origin"],
                                   operation_deadline, 1024).strip()
            if observed_origin != locator.encode("ascii"):
                raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            binding = workspace / ".git" / "oscal-binding"
            expected = json.dumps([str(tenant), str(source), locator],
                                  separators=(",", ":")).encode()
            if not binding.exists() and not binding.is_symlink() and create:
                # A previous process may have stopped after init but before creating the
                # binding. Recover only an empty repository, never an existing clone.
                if _git(workspace, ["for-each-ref"], operation_deadline, 64):
                    raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
                fd_binding = os.open(binding, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                     0o600)
                try:
                    os.write(fd_binding, expected)
                    os.fsync(fd_binding)
                finally:
                    os.close(fd_binding)
            if (binding.is_symlink() or not binding.is_file() or binding.read_bytes() != expected
                or binding.stat().st_uid != os.geteuid()):
                raise AcquisitionError("REPOSITORY_STORAGE_UNAVAILABLE")
            yield workspace
        finally:
            os.close(fd)










