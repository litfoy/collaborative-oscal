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

from app.application.git_adapter import AcquisitionError, GitAdapter
from app.application.git_repositories import GovernanceRepositoryService
from app.application.repository_contracts import RegisterSource, RepositoryError
from app.application.repository_validator import CandidateRejected, ValidatorService
from tests.repository_fixtures import (
    LOCATOR_A,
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
    tree = GitAdapter(transport).prepare(LOCATOR_A, REF, ("scope",), limits(), deadline)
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
    tree = GitAdapter(LocalGitTransport({LOCATOR_A: upstream})).prepare(
        LOCATOR_A, REF, (".",), limits(), deadline,
    )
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
        GitAdapter(LocalGitTransport({LOCATOR_A: upstream})).prepare(
            LOCATOR_A, REF, roots, constrained, deadline,
        )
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
