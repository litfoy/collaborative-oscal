# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import errno
import hashlib
import os
import re
import selectors
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from time import monotonic

from app.application.git_repositories.repository_policy import (
    RepositoryLimits,
    safe_component,
    within,
)
from app.infrastructure.git.git_transport import AcquisitionTransport

_GIT_ID = {"sha1": re.compile(rb"[0-9a-f]{40}"), "sha256": re.compile(rb"[0-9a-f]{64}")}


class AcquisitionError(Exception):
    def __init__(self, code: str, *, path: str | None = None) -> None:
        self.code = code
        self.path = path
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class PinnedTree:
    commit: str
    object_format: str
    files: dict[str, bytes]
    all_paths: frozenset[str]
    directories: frozenset[str]
    workspace_files: dict[str, bytes] | None = None


def _git(directory: Path, args: list[str], deadline: float, output_limit: int) -> bytes:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise AcquisitionError("ACQUISITION_TIMEOUT")
    env = {
        "PATH": os.defpath + ":/opt/homebrew/bin",
        "HOME": str(directory),
        "XDG_CONFIG_HOME": str(directory),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "LC_ALL": "C",
    }
    try:
        with subprocess.Popen(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(directory), *args],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process, selectors.DefaultSelector() as selector:
            try:
                assert process.stdout is not None
                selector.register(process.stdout, selectors.EVENT_READ)
                data = bytearray()
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise AcquisitionError("ACQUISITION_TIMEOUT")
                    read_size = min(65536, output_limit + 1 - len(data))
                    block = os.read(process.stdout.fileno(), read_size)
                    if not block:
                        break
                    data.extend(block)
                    if len(data) > output_limit:
                        raise AcquisitionError("ACQUISITION_LIMIT")
                if process.wait(timeout=max(0, deadline - monotonic())) != 0:
                    raise AcquisitionError("GIT_OBJECTS_UNAVAILABLE")
                return bytes(data)
            finally:
                if process.poll() is None:
                    process.kill()
    except subprocess.TimeoutExpired:
        raise AcquisitionError("ACQUISITION_TIMEOUT") from None
    except OSError:
        raise AcquisitionError("GIT_OBJECTS_UNAVAILABLE") from None


class GitAdapter:
    def __init__(self, transport: AcquisitionTransport | None = None) -> None:
        self._transport = transport

    @property
    def acquisition_available(self) -> bool:
        return self._transport is not None

    def initialize_governance(self, workspace: Path) -> None:
        _git(
            workspace, ["init", "--quiet", "--template=", "--initial-branch=main"],
            monotonic() + 5, 0,
        )

    def is_governance_repository(self, workspace: Path) -> bool:
        if not (workspace / ".git").is_dir() or (workspace / ".git").is_symlink():
            return False
        return _git(workspace, ["rev-parse", "--show-prefix"], monotonic() + 5, 32) == b"\n"

    def prepare_local(
        self, repository: Path, locator: str, ref: str, roots: tuple[str, ...],
        limits: RepositoryLimits, deadline: float,
    ) -> PinnedTree:
        if self._transport is None:
            raise AcquisitionError("LIVE_ACQUISITION_DISABLED")
        git_dir = repository / ".git"
        before = self._storage_size(git_dir, limits, deadline)
        config = (git_dir / "config").read_bytes()
        pin = self._transport.acquire(locator, ref, repository, limits, deadline)
        if (git_dir / "config").read_bytes() != config:
            raise AcquisitionError("UNSAFE_GIT_STAGING")
        self._check_staging(git_dir, limits, deadline, max_bytes=limits.tenant_bytes)
        after = self._storage_size(git_dir, limits, deadline)
        if after - before > limits.transfer_bytes:
            raise AcquisitionError("ACQUISITION_LIMIT")
        tree = self._tree(repository, pin, roots, limits, deadline)
        assert tree.workspace_files is not None
        workspace_bytes = sum(len(content) for content in tree.workspace_files.values())
        if after + workspace_bytes > limits.tenant_bytes:
            raise AcquisitionError("REPOSITORY_STORAGE_LIMIT")
        return tree

    @staticmethod
    def _storage_size(directory: Path, limits: RepositoryLimits, deadline: float) -> int:
        total = entries = 0
        for root, dirs, files in os.walk(directory, followlinks=False):
            for name in dirs + files:
                entries += 1
                path = Path(root) / name
                if monotonic() >= deadline or entries > limits.objects * 4 + 300:
                    raise AcquisitionError("ACQUISITION_LIMIT")
                if path.is_symlink() or name.endswith(".promisor"):
                    raise AcquisitionError("UNSAFE_GIT_STAGING")
                if name in files:
                    info = path.stat()
                    if info.st_nlink != 1:
                        raise AcquisitionError("UNSAFE_GIT_STAGING")
                    total += info.st_size
        if total > limits.tenant_bytes:
            raise AcquisitionError("REPOSITORY_STORAGE_LIMIT")
        return total

    def protect(self, repository: Path, commit: str) -> None:
        _git(repository, ["update-ref", f"refs/oscal/pins/{commit}", commit],
             monotonic() + 5, 0)
        observed = _git(repository, ["rev-parse", "--verify", f"refs/oscal/pins/{commit}"],
                        monotonic() + 5, 65).strip()
        if observed != commit.encode("ascii"):
            raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")
        try:
            git_dir = repository / ".git"
            for base in (git_dir / "objects", git_dir / "refs" / "oscal"):
                for root, dirs, files in os.walk(base, followlinks=False):
                    for name in files:
                        with (Path(root) / name).open("rb") as handle:
                            os.fsync(handle.fileno())
                    self._fsync_directory(Path(root))
            for parent in (git_dir / "refs", git_dir):
                self._fsync_directory(parent)
        except OSError:
            raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE") from None

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            try:
                os.fsync(descriptor)
            except OSError as error:
                if error.errno not in {errno.EINVAL, errno.ENOTSUP}:
                    raise
        finally:
            os.close(descriptor)

    def original(self, repository: Path, commit: str, path: str, length: int) -> bytes:
        # Both commit and path come from the database binding; never consult HEAD.
        listing = _git(repository, ["ls-tree", "-z", commit, "--", path],
                       monotonic() + 5, 1024)
        if len(listing.split(b"\0")) != 2:
            raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")
        fields, actual_path = listing[:-1].split(b"\t", 1)
        mode, kind, oid = fields.split()
        if (actual_path.decode("utf-8") != path or kind != b"blob"
            or mode not in {b"100644", b"100755"}):
            raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")
        return _git(repository, ["cat-file", "blob", oid.decode("ascii")],
                    monotonic() + 5, length)

    def verify_pin(self, repository: Path, commit: str) -> None:
        observed = _git(repository, ["rev-parse", "--verify", f"refs/oscal/pins/{commit}"],
                        monotonic() + 5, 65).strip()
        if observed != commit.encode("ascii") or _git(
            repository, ["cat-file", "-t", commit], monotonic() + 5, 16,
        ) != b"commit\n":
            raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")

    def advance(self, repository: Path, tree: PinnedTree) -> None:
        """Materialize only checked regular files; never invoke checkout filters or hooks."""
        assert tree.workspace_files is not None
        marker = repository / ".git" / "oscal-current"
        marker.unlink(missing_ok=True)
        for root, dirs, files in os.walk(repository, topdown=False, followlinks=False):
            for name in files:
                path = Path(root) / name
                if path.relative_to(repository).parts[0] not in {".git", ".oscal-lock"}:
                    path.unlink()
            for name in dirs:
                path = Path(root) / name
                if path.relative_to(repository).parts[0] != ".git":
                    path.rmdir()
        for name, content in tree.workspace_files.items():
            target = repository / name
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            target.write_bytes(content)
            target.chmod(0o600)
        _git(repository, ["-c", "core.logAllRefUpdates=false", "symbolic-ref", "HEAD",
                          "refs/oscal/pins/" + tree.commit], monotonic() + 5, 0)
        _git(repository, ["read-tree", "--reset", tree.commit], monotonic() + 5, 0)
        temporary = repository / ".git" / "oscal-current.tmp"
        temporary.write_text(tree.commit, encoding="ascii")
        temporary.replace(marker)

    def recover(self, repository: Path, commit: str, roots: tuple[str, ...],
                limits: RepositoryLimits) -> None:
        marker = repository / ".git" / "oscal-current"
        if marker.is_file() and marker.read_text(encoding="ascii") == commit:
            return
        self.verify_pin(repository, commit)
        tree = self._tree(repository, commit, roots, limits, monotonic() + limits.seconds)
        self.advance(repository, tree)

    @staticmethod
    def _check_staging(repository: Path, limits: RepositoryLimits, deadline: float, *,
                       max_bytes: int | None = None) -> None:
        objects_info = repository / "objects" / "info"
        if (
            (repository / "shallow").exists()
            or (repository / "objects" / "pack" / "multi-pack-index").is_symlink()
            or (objects_info / "alternates").exists()
            or (objects_info / "http-alternates").exists()
        ):
            raise AcquisitionError("UNSAFE_GIT_STAGING")
        total = entries = 0
        for root, directories, files in os.walk(repository, followlinks=False):
            for name in directories + files:
                entries += 1
                path = Path(root) / name
                if (monotonic() >= deadline or entries > limits.objects + 300):
                    raise AcquisitionError("ACQUISITION_LIMIT")
                if path.is_symlink() or name.endswith(".promisor"):
                    raise AcquisitionError("UNSAFE_GIT_STAGING")
                if name in files:
                    if not path.is_file() or path.stat().st_nlink != 1:
                        raise AcquisitionError("UNSAFE_GIT_STAGING")
                    total += path.stat().st_size
                    if total > (max_bytes if max_bytes is not None else limits.transfer_bytes):
                        raise AcquisitionError("ACQUISITION_LIMIT")

    def _tree(
        self, repository: Path, pin: str, roots: tuple[str, ...], limits: RepositoryLimits,
        deadline: float,
    ) -> PinnedTree:
        def git(args: list[str], output_limit: int) -> bytes:
            return _git(repository, args, deadline, output_limit)

        fmt = git(["rev-parse", "--show-object-format"], 16).strip().decode("ascii")
        if fmt not in _GIT_ID or not _GIT_ID[fmt].fullmatch(pin.encode("utf-8")):
            raise AcquisitionError("INVALID_COMMIT_PIN")
        objects = git(
            ["cat-file", "--batch-all-objects",
             "--batch-check=%(objectname) %(objecttype) %(objectsize)"],
            (limits.objects + 1) * 100,
        ).splitlines()
        sizes: dict[bytes, int] = {}
        expanded = 0
        if len(objects) > limits.objects:
            raise AcquisitionError("ACQUISITION_LIMIT")
        for row in objects:
            oid, kind, size_text = row.split()
            size = int(size_text)
            expanded += size
            if expanded > limits.tree_bytes:
                raise AcquisitionError("ACQUISITION_LIMIT")
            if kind == b"blob":
                sizes[oid] = size
        if git(["cat-file", "-t", pin], 16) != b"commit\n":
            raise AcquisitionError("INVALID_COMMIT_PIN")
        git(["fsck", "--strict", "--no-reflogs", "--no-dangling", pin], 4096)
        listing = git(["ls-tree", "-r", "-t", "-z", pin], (limits.files + limits.objects) * 620)
        files: dict[str, bytes] = {}
        all_paths: set[str] = set()
        directories: set[str] = set()
        aliases: set[str] = set()
        tree_size = 0
        for entry in listing.split(b"\0")[:-1]:
            fields, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = fields.split()
            path = self._safe_path(raw_path, limits.tree_depth)
            alias = unicodedata.normalize("NFC", path).casefold()
            if alias in aliases:
                raise AcquisitionError("UNSAFE_REPOSITORY_PATH")
            aliases.add(alias)
            if len(aliases) > limits.objects + limits.files:
                raise AcquisitionError("ACQUISITION_LIMIT")
            if mode == b"040000" and kind == b"tree":
                directories.add(path)
                continue
            if mode not in {b"100644", b"100755"} or kind != b"blob" or oid not in sizes:
                raise AcquisitionError("UNSAFE_REPOSITORY_ENTRY")
            if path.split("/")[0] == ".oscal-lock":
                raise AcquisitionError("UNSAFE_REPOSITORY_ENTRY")
            all_paths.add(path)
            if len(all_paths) > limits.files:
                raise AcquisitionError("ACQUISITION_LIMIT")
            filename = path.rsplit("/", 1)[-1].casefold()
            if filename in {".gitattributes", ".gitmodules", ".lfsconfig"}:
                # Inert configuration; never pass it to Git checkout or document discovery.
                pass
            size = sizes[oid]
            tree_size += size
            if size > limits.file_bytes or tree_size > limits.tree_bytes:
                raise AcquisitionError("ACQUISITION_LIMIT", path=path)
            content = git(["cat-file", "blob", oid.decode("ascii")], size)
            blob_header = f"blob {len(content)}\0".encode("ascii")
            digest = hashlib.new(fmt, blob_header + content, usedforsecurity=False).hexdigest()
            if len(content) != size or digest.encode("ascii") != oid:
                raise AcquisitionError("GIT_BLOB_INTEGRITY", path=path)
            if content.startswith(b"version https://git-lfs.github.com/spec/v1"):
                raise AcquisitionError("GIT_LFS_UNSUPPORTED", path=path)
            files[path] = content
        if any(root != "." and root not in directories for root in roots):
            raise AcquisitionError("REPOSITORY_ROOT_MISSING")
        scoped = {path: content for path, content in files.items()
                  if any(within(path, root) and path != root for root in roots)
                  and path.rsplit("/", 1)[-1].casefold() not in
                  {".gitattributes", ".gitmodules", ".lfsconfig"}}
        return PinnedTree(pin, fmt, scoped, frozenset(all_paths), frozenset(directories), files)

    @staticmethod
    def _safe_path(raw_path: bytes, max_depth: int) -> str:
        try:
            path = raw_path.decode("utf-8", errors="strict")
        except UnicodeError:
            raise AcquisitionError("UNSAFE_REPOSITORY_PATH") from None
        parts = path.split("/")
        if len(raw_path) > 512 or len(parts) > max_depth or not all(map(safe_component, parts)):
            raise AcquisitionError("UNSAFE_REPOSITORY_PATH")
        return path




















