# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import hashlib
import os
import re
import selectors
import subprocess
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Protocol

from app.application.repository_policy import RepositoryLimits, safe_component, within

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


class AcquisitionTransport(Protocol):
    """Trusted implementation must confine acquisition and return a single immutable pin.

    No upstream transport is wired by this increment. The test implementation populates
    the server-created bare repository from explicitly controlled local Git fixtures.
    """

    def acquire(
        self, locator: str, ref: str, repository: Path, limits: RepositoryLimits, deadline: float
    ) -> str: ...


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

    def prepare(
        self, locator: str, ref: str, roots: tuple[str, ...], limits: RepositoryLimits,
        deadline: float,
    ) -> PinnedTree:
        if self._transport is None:
            raise AcquisitionError("LIVE_ACQUISITION_DISABLED")
        try:
            with TemporaryDirectory(prefix="oscal-technical-") as temporary:
                repository = Path(temporary)
                _git(repository, ["init", "--bare", "--quiet", "--template="], deadline, 0)
                initial_entries = {entry.name for entry in repository.iterdir()}
                config = (repository / "config").read_bytes()
                pin = self._transport.acquire(locator, ref, repository, limits, deadline)
                self._check_staging(repository, limits, deadline)
                if (
                    {entry.name for entry in repository.iterdir()} - initial_entries - {"shallow"}
                    or (repository / "config").read_bytes() != config
                ):
                    raise AcquisitionError("UNSAFE_GIT_STAGING")
                return self._tree(repository, pin, roots, limits, deadline)
        except OSError:
            raise AcquisitionError("GIT_OBJECTS_UNAVAILABLE") from None

    @staticmethod
    def _check_staging(repository: Path, limits: RepositoryLimits, deadline: float) -> None:
        objects_info = repository / "objects" / "info"
        if (
            (objects_info / "alternates").exists()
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
                    if total > limits.transfer_bytes:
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
            all_paths.add(path)
            if len(all_paths) > limits.files:
                raise AcquisitionError("ACQUISITION_LIMIT")
            if not any(within(path, root) and path != root for root in roots):
                continue
            filename = path.rsplit("/", 1)[-1].casefold()
            if filename in {".gitattributes", ".gitmodules", ".lfsconfig"}:
                # Inert configuration; never pass it to Git checkout or document discovery.
                continue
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
        return PinnedTree(pin, fmt, files, frozenset(all_paths), frozenset(directories))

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



