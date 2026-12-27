# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic
from uuid import uuid4

import pytest
from collaborative_oscal_oscal.repository_catalogs import is_governance_workspace
from pydantic import ValidationError

from app.api.repository_schemas import RegisterSource
from app.application.git_repositories.governance_repository_service import (
    GovernanceRepositoryService,
)
from app.application.repository_contracts import RepositoryError
from app.application.validation.validator_service import CandidateRejected, ValidatorService
from app.config import Settings
from app.infrastructure.git.git_adapter import AcquisitionError, GitAdapter
from app.infrastructure.git.git_workspace import GitWorkspace
from tests.repository_fixtures import (
    LOCATOR_A,
    LOCATOR_B,
    RAW_CATALOG,
    REF,
    LocalGitTransport,
    commit,
    git,
    init,
    limits,
)


@pytest.mark.parametrize("locator", [
    "http://git.example.test/team/repo", "file:///tmp/test", "ssh://git.example.test/team/repo",
    "https://user:secret@git.example.test/team/repo", "https://127.0.0.1/team/repo",
    "https://[::1]/team/repo", "https://git.example.test:443/team/repo",
    "https://abc.internal/team/repo", "https://git.example.test/team/%2e%2e",
    "https://git.example.test/team/repo?redirect=1", "https://git.example.test/team/repo#fragment",
    "https://git.example.test/team/../repo", "https://git.example.test/team\\repo",
])
def test_locator_rejects_unapproved_transport_and_ambiguous_syntax(locator: str) -> None:
    with pytest.raises(ValidationError):
        RegisterSource(locator=locator, name="Test", ref=REF, roots=(".",))


@pytest.mark.parametrize(("roots", "ref"), [
    (("../scope",), REF), (("/scope",), REF), (("scope/%2f",), REF), ((".git",), REF),
    (("docs", "docs/other"), REF), (("DocS", "docs/other"), REF), ((".",), "HEAD"),
    ((".",), "refs/heads/../hidden"), ((".",), "refs/heads/main^{tree}"),
])
def test_roots_and_refs_are_bounded(roots: tuple[str, ...], ref: str) -> None:
    with pytest.raises(ValidationError):
        RegisterSource(locator=LOCATOR_A, name="Test", ref=ref, roots=roots)


def prepare_test(tmp_path: Path, adapter: GitAdapter, roots: tuple[str, ...],
                 deadline: float, *, constrained=None):
    root = tmp_path / "private-clones"
    root.mkdir(mode=0o700, exist_ok=True)
    with GitWorkspace(root).locked(uuid4(), uuid4(), LOCATOR_A, create=True,
                                   deadline=deadline) as repository:
        return adapter.prepare_local(repository, LOCATOR_A, REF, roots,
                                     constrained or limits(), deadline)


def test_inspection_reads_only_one_pin_and_preserves_exact_bytes(tmp_path: Path) -> None:
    upstream = init(tmp_path / "source")
    first = commit(upstream, {
        "scope/standalone/unconventional": RAW_CATALOG,
        "scope/nested/.trestle/.keep": b"",
        "scope/nested/catalogs/test/catalog.json": RAW_CATALOG,
        "scope/reports/ar.json": b'{"assessment-results":{"not-validated":true}}',
        "other/invalid.json": b"{",
    })
    transport = LocalGitTransport({LOCATOR_A: upstream})
    transport.after_pin = lambda _: commit(upstream, {"scope/standalone/unconventional": b"{"})
    deadline = monotonic() + 10
    tree = prepare_test(tmp_path, GitAdapter(transport), ("scope",), deadline)
    results = ValidatorService().validate(tree, limits(), deadline)
    assert tree.commit == first != git(upstream, "rev-parse", REF)
    assert [item.occurrence.path for item in results] == [
        "scope/nested/catalogs/test/catalog.json", "scope/standalone/unconventional",
    ]
    assert all(item.content == RAW_CATALOG for item in results)
    occurrence = results[0].occurrence
    assert occurrence.raw_sha256 == hashlib.sha256(RAW_CATALOG).hexdigest()
    assert occurrence.parsed_sha256 != occurrence.raw_sha256
    assert occurrence.validation.validator == "jsonschema"
    assert transport.calls == [(LOCATOR_A, REF)]


@pytest.mark.parametrize(("variant", "code"), [
    ("shell", "CATALOG_SPLIT_UNSUPPORTED"), ("fragments", "CATALOG_SPLIT_UNSUPPORTED"),
    ("orphan", "CATALOG_SPLIT_UNSUPPORTED"), ("yaml", "CATALOG_JSON_REQUIRED"),
    ("malformed", "CATALOG_DISCOVERY_AMBIGUOUS"), ("duplicate", "CATALOG_DISCOVERY_AMBIGUOUS"),
])
def test_discovery_fails_closed(tmp_path: Path, variant: str, code: str) -> None:
    upstream = init(tmp_path / "source")
    prefix = "workspace/catalogs/project/"
    shell = json.loads(RAW_CATALOG)
    shell["catalog"].pop("groups")
    fixtures = {
        "shell": {prefix + "catalog.json": json.dumps(shell).encode()},
        "fragments": {prefix + "catalog.json": RAW_CATALOG,
                      prefix + "catalog/groups/00000__group.json": b'{"group":{}}'},
        "orphan": {prefix + "controls.json": b'{"controls":[]}'},
        "yaml": {prefix + "catalog.yaml": b"catalog: {}"},
        "malformed": {"broken.json": b"not-json"},
        "duplicate": {"broken.json": b'{"catalog":{},"catalog":{}}'},
    }
    commit(upstream, fixtures[variant] | {"workspace/.trestle/.keep": b""})
    deadline = monotonic() + 10
    tree = prepare_test(tmp_path, GitAdapter(LocalGitTransport({LOCATOR_A: upstream})),
                        (".",), deadline)
    with pytest.raises(CandidateRejected) as raised:
        ValidatorService().validate(tree, limits(), deadline)
    assert code in {issue.code for issue in raised.value.issues}


@pytest.mark.parametrize(("kind", "code"), [
    ("symlink", "UNSAFE_REPOSITORY_ENTRY"), ("submodule", "UNSAFE_REPOSITORY_ENTRY"),
    ("encoded", "UNSAFE_REPOSITORY_PATH"), ("lfs", "GIT_LFS_UNSUPPORTED"),
    ("objects", "ACQUISITION_LIMIT"), ("files", "ACQUISITION_LIMIT"),
    ("transfer", "ACQUISITION_LIMIT"), ("expansion", "ACQUISITION_LIMIT"),
    ("document", "ACQUISITION_LIMIT"), ("missing-root", "REPOSITORY_ROOT_MISSING"),
    ("timeout", "ACQUISITION_TIMEOUT"),
])
def test_acquisition_limits_and_unsafe_entries(tmp_path: Path, kind: str, code: str) -> None:
    upstream = init(tmp_path / "source")
    first = commit(upstream, {"scope/catalog.json": RAW_CATALOG})
    roots = ("scope",)
    constrained = limits()
    deadline = monotonic() + 10
    if kind == "symlink":
        (upstream / "scope/link").symlink_to("/outside")
        commit(upstream, {})
    if kind == "submodule":
        git(upstream, "update-index", "--add", "--cacheinfo", f"160000,{first},scope/submodule")
        git(upstream, "-c", "user.name=Test", "-c", "user.email=t@example.test",
            "-c", "commit.gpgsign=false", "commit", "-m", "Gitlink")
    if kind == "encoded":
        commit(upstream, {"scope/%2e%2e": b"file"})
    if kind == "lfs":
        commit(upstream, {"scope/file": b"version https://git-lfs.github.com/spec/v1\n"})
    if kind == "objects":
        constrained = limits(objects=2)
    if kind == "files":
        commit(upstream, {"scope/another": b"other"})
        constrained = limits(files=1)
    if kind == "transfer":
        constrained = limits(transfer_bytes=1)
    if kind == "expansion":
        constrained = limits(tree_bytes=1)
    if kind == "document":
        constrained = limits(file_bytes=1)
    if kind == "missing-root":
        roots = ("missing",)
    if kind == "timeout":
        deadline = monotonic() - 1
    with pytest.raises(AcquisitionError) as error:
        prepare_test(tmp_path, GitAdapter(LocalGitTransport({LOCATOR_A: upstream})),
                     roots, deadline, constrained=constrained)
    assert error.value.code == code


def test_governance_initialization_is_private_idempotent_and_local(tmp_path: Path) -> None:
    root = tmp_path.resolve() / "private"
    root.mkdir(mode=0o700)
    service = GovernanceRepositoryService(GitAdapter(), ValidatorService(), root)
    tenant, other = uuid4(), uuid4()
    with ThreadPoolExecutor(max_workers=2) as threads:
        list(threads.map(service.initialize, (tenant, tenant)))
    service.initialize(other)
    workspace = root / str(tenant) / "governance"
    assert is_governance_workspace(workspace)
    assert (workspace / "catalogs/.keep").is_file()
    assert (workspace / "mapping-collections/.keep").is_file()
    assert git(workspace, "remote") == ""
    assert git(workspace, "rev-list", "--all") == ""
    assert workspace.stat().st_mode & 0o077 == 0
    (root / str(tenant) / "governance" / ".trestle/.keep").unlink()
    with pytest.raises(RepositoryError, match="unavailable"):
        service.initialize(tenant)


def test_durable_clone_incremental_fetch_and_offline_original(tmp_path: Path) -> None:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    upstream = init(tmp_path / "publisher")
    first = commit(upstream, {"catalogs/current.json": RAW_CATALOG})
    workspace = GitWorkspace(root)
    tenant, source, other = uuid4(), uuid4(), uuid4()
    governance = GovernanceRepositoryService(GitAdapter(), ValidatorService(), root)
    governance.initialize(tenant)
    governance.initialize(tenant)
    governance_path = root / str(tenant) / "governance"
    governance_inode = (governance_path / ".git").stat().st_ino
    adapter = GitAdapter(LocalGitTransport({LOCATOR_A: upstream}))
    path = "catalogs/current.json"
    with workspace.locked(tenant, source, LOCATOR_A, create=True) as clone:
        initial_git = (clone / ".git").stat().st_ino
        tree = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(), monotonic() + 10)
        assert tree.commit == first
        adapter.protect(clone, first)
        adapter.advance(clone, tree)
        assert (clone / path).read_bytes() == RAW_CATALOG
    second = commit(upstream, {path: RAW_CATALOG + b"\n"})
    with workspace.locked(tenant, source, LOCATOR_A, create=True) as clone:
        assert (clone / ".git").stat().st_ino == initial_git
        tree = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(), monotonic() + 10)
        assert tree.commit == second
        adapter.protect(clone, second)
        adapter.advance(clone, tree)
        assert git(clone, "cat-file", "-t", first) == "commit"
        assert git(clone, "status", "--porcelain") == ""
        assert adapter.original(clone, first, path, len(RAW_CATALOG)) == RAW_CATALOG
        assert (clone / path).read_bytes() == RAW_CATALOG + b"\n"
    upstream.rename(upstream.with_name("publisher-offline"))
    with workspace.locked(tenant, source, LOCATOR_A, create=False) as clone:
        assert adapter.original(clone, second, path, len(RAW_CATALOG) + 1) == RAW_CATALOG + b"\n"
        (clone / ".git/oscal-current").unlink()
        (clone / path).write_bytes(b"interrupted")
        adapter.recover(clone, second, (".",), limits())
        assert (clone / path).read_bytes() == RAW_CATALOG + b"\n"
        assert git(clone, "status", "--porcelain") == ""
    second_source = uuid4()
    with workspace.locked(tenant, second_source, LOCATOR_A, create=True) as clone:
        assert clone != root / str(tenant) / "technical" / str(source)
        # This independent source is registered locally but cannot read another clone.
        with pytest.raises(AcquisitionError, match="GIT_OBJECTS_UNAVAILABLE"):
            adapter.original(clone, second, path, len(RAW_CATALOG) + 1)
    assert (governance_path / ".git").stat().st_ino == governance_inode
    assert is_governance_workspace(governance_path)
    with pytest.raises(AcquisitionError, match="REPOSITORY_STORAGE_UNAVAILABLE"):
        with workspace.locked(other, source, LOCATOR_A, create=False):
            pass
    with pytest.raises(AcquisitionError, match="REPOSITORY_STORAGE_UNAVAILABLE"):
        with workspace.locked(tenant, source, LOCATOR_B, create=False):
            pass
    stolen_source = uuid4()
    original_path = root / str(tenant) / "technical" / str(source)
    stolen_path = original_path.with_name(str(stolen_source))
    original_path.rename(stolen_path)
    with pytest.raises(AcquisitionError, match="REPOSITORY_STORAGE_UNAVAILABLE"):
        with workspace.locked(tenant, stolen_source, LOCATOR_A, create=False):
            pass
    stolen_path.rename(original_path)


def test_root_fallback_conflict_and_private_directory_checks(tmp_path: Path) -> None:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    assert Settings(_env_file=None, governance_repository_root=root).repository_root == root
    assert Settings(_env_file=None, repository_root=root,
                    governance_repository_root=root).repository_root == root
    with pytest.raises(ValidationError, match="conflicts"):
        Settings(_env_file=None, repository_root=root,
                 governance_repository_root=tmp_path / "different")
    root.chmod(0o755)
    with pytest.raises(AcquisitionError, match="REPOSITORY_STORAGE_UNAVAILABLE"):
        with GitWorkspace(root).locked(uuid4(), uuid4(), LOCATOR_A, create=True):
            pass


def test_invalid_candidate_preserves_pinned_clone_and_worktree(tmp_path: Path) -> None:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    upstream = init(tmp_path / "publisher")
    good = commit(upstream, {"catalog.json": RAW_CATALOG})
    adapter = GitAdapter(LocalGitTransport({LOCATOR_A: upstream}))
    workspace = GitWorkspace(root)
    tenant, source = uuid4(), uuid4()
    with workspace.locked(tenant, source, LOCATOR_A, create=True) as clone:
        tree = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(), monotonic() + 10)
        assert len(ValidatorService().validate(tree, limits(), monotonic() + 10)) == 1
        adapter.protect(clone, good)
        adapter.advance(clone, tree)
    bad = commit(upstream, {"valid.json": RAW_CATALOG, "invalid.json": b'{"catalog":{}}'})
    with workspace.locked(tenant, source, LOCATOR_A, create=True) as clone:
        tree = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(), monotonic() + 10)
        assert tree.commit == bad
        with pytest.raises(CandidateRejected):
            ValidatorService().validate(tree, limits(), monotonic() + 10)
        adapter.verify_pin(clone, good)
        assert adapter.original(clone, good, "catalog.json", len(RAW_CATALOG)) == RAW_CATALOG
        assert (clone / "catalog.json").read_bytes() == RAW_CATALOG
        assert not (clone / "valid.json").exists()


def test_unrelated_model_can_pin_an_empty_catalog_view(tmp_path: Path) -> None:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    upstream = init(tmp_path / "publisher")
    pin = commit(upstream, {"ar.json": b'{"assessment-results":{"not-validated":true}}'})
    adapter = GitAdapter(LocalGitTransport({LOCATOR_A: upstream}))
    with GitWorkspace(root).locked(uuid4(), uuid4(), LOCATOR_A, create=True) as clone:
        tree = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(), monotonic() + 10)
        assert ValidatorService().validate(tree, limits(), monotonic() + 10) == ()
        adapter.protect(clone, pin)
        adapter.advance(clone, tree)
        adapter.verify_pin(clone, pin)
        assert (clone / "ar.json").read_bytes() == b'{"assessment-results":{"not-validated":true}}'


def test_interrupted_advance_invalidates_marker_before_mutating_worktree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    upstream = init(tmp_path / "publisher")
    first = commit(upstream, {"catalog.json": RAW_CATALOG})
    adapter = GitAdapter(LocalGitTransport({LOCATOR_A: upstream}))
    with GitWorkspace(root).locked(uuid4(), uuid4(), LOCATOR_A, create=True) as clone:
        tree = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(), monotonic() + 10)
        adapter.protect(clone, first)
        adapter.advance(clone, tree)
        second = commit(upstream, {"catalog.json": RAW_CATALOG + b"\n"})
        candidate = adapter.prepare_local(clone, LOCATOR_A, REF, (".",), limits(),
                                          monotonic() + 10)
        adapter.protect(clone, second)
        original_write = Path.write_bytes

        def fail_once(path: Path, content: bytes) -> int:
            if path == clone / "catalog.json":
                raise OSError("Interrupted worktree write")
            return original_write(path, content)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "write_bytes", fail_once)
            with pytest.raises(OSError, match="Interrupted worktree write"):
                adapter.advance(clone, candidate)
        assert not (clone / ".git/oscal-current").exists()
        adapter.recover(clone, second, (".",), limits())
        assert (clone / "catalog.json").read_bytes() == RAW_CATALOG + b"\n"
        assert git(clone, "status", "--porcelain") == ""
