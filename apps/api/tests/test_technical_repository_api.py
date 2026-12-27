# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx2 import Response
from sqlalchemy import event, text
from sqlalchemy.orm import Session, sessionmaker

from app.api import dependencies
from app.api import technical_repository_routes as routes
from app.application.authorization import ROLE_PERMISSIONS
from app.application.git_repositories.repository_policy import RepositoryPolicy
from app.application.git_repositories.technical_repository_service import (
    RepositoryActor,
    TechnicalRepositoryService,
)
from app.application.repository_contracts import RepositoryError
from app.application.services import GrcService
from app.application.validation.validator_service import ValidatorService
from app.authentication.tokens import InvalidAccessToken
from app.config import Settings
from app.domain.identity.models import Permission, TenantRole
from app.infrastructure.git.git_adapter import GitAdapter
from app.main import app
from app.persistence.command_boundary import CommandBoundary, CommandLimits
from app.persistence.git_repositories.repository_models import TechnicalSourceRecord
from app.persistence.identity import SQLIdentityRepository, SQLMembershipRepository
from app.persistence.repositories import SQLAlchemyUnitOfWork
from tests.database_role_harness import OwnerCleanup
from tests.repository_fixtures import (
    LOCATOR_A,
    LOCATOR_B,
    RAW_CATALOG,
    REF,
    LocalGitTransport,
    commit,
    git,
    init,
    policy,
)

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]
ISSUER = "https://identity.example.test"
COMMAND_LIMITS = CommandLimits.interactive(Settings(_env_file=None))


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def registration(locator: str = LOCATOR_A, *, roots: tuple[str, ...] = (".",)) -> dict:
    return {"name": "Team Catalogs", "locator": locator, "roots": list(roots), "ref": REF}


@dataclass
class Harness:
    client: TestClient
    base: str
    other: str
    admin: str
    viewer: str
    editor: str
    inactive: str
    actor: RepositoryActor
    own: sessionmaker[Session]
    runtime: sessionmaker[Session]
    transport: LocalGitTransport
    scope: RepositoryPolicy
    upstream_a: Path
    upstream_b: Path
    root: Path

    def service(self, *, scope: RepositoryPolicy | None = None,
                offline: bool = False) -> TechnicalRepositoryService:
        service = TechnicalRepositoryService(
            GitAdapter(None if offline else self.transport), ValidatorService(),
            scope or self.scope, self.runtime, COMMAND_LIMITS, routes._authorize, self.root,
        )
        app.dependency_overrides[routes.get_technical_repository_service] = lambda: service
        return service

    def register(self, locator: str = LOCATOR_A, *, roots: tuple[str, ...] = (".",)) -> str:
        response = self.client.post(
            self.base, headers=auth(self.admin), json=registration(locator, roots=roots),
        )
        assert response.status_code == 201, response.text
        return self.base + "/" + response.json()["id"]

    def sync(self, url: str, *, token: str | None = None) -> Response:
        return self.client.post(url + "/sync", headers=auth(token or self.admin))

    def status(self, url: str) -> dict:
        response = self.client.get(url + "/sync-status", headers=auth(self.viewer))
        assert response.status_code == 200, response.text
        return response.json()

    def change_admin(self, role: str, status: str = "active") -> None:
        with CommandBoundary(self.own, COMMAND_LIMITS).transaction() as session:
            SQLMembershipRepository(session).assign(
                tenant_id=self.actor.tenant_id, user_id=self.actor.user_id,
                role=role, status=status,
            )


@pytest.fixture
def repos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, owner_session_factory: sessionmaker[Session],
    runtime_session_factory: sessionmaker[Session], owner_cleanup: OwnerCleanup,
):
    own = owner_session_factory
    runtime = runtime_session_factory
    grc = GrcService(lambda: SQLAlchemyUnitOfWork(own))
    tenant = grc.create_tenant("Repository tests", f"repo-{uuid4().hex}").id
    other = grc.create_tenant("Other tenant", f"repo-{uuid4().hex}").id
    tokens: dict[str, UUID] = {}
    with CommandBoundary(own, COMMAND_LIMITS).transaction() as session:
        for role, status, memberships in (
            ("tenant_admin", "active", (tenant,)), ("viewer", "active", (tenant, other)),
            ("catalog_editor", "active", (tenant,)), ("tenant_admin", "inactive", (tenant,)),
        ):
            token = uuid4().hex
            identity = SQLIdentityRepository(session).get_or_create(
                issuer=ISSUER, subject=token, display_name=role, email=None,
            )
            tokens[token] = identity.id
            for membership in memberships:
                SQLMembershipRepository(session).assign(
                    tenant_id=membership, user_id=identity.id, role=role, status=status,
                )
    admin, viewer, editor, inactive = tokens

    def cleanup(connection):
        for table in ("technical_repository_catalogs", "technical_repository_snapshots",
                      "technical_repository_sources", "tenant_memberships", "tenants"):
            if table == "technical_repository_snapshots":
                connection.execute(text("""
                    UPDATE technical_repository_sources
                    SET snapshot_id = NULL, generation = 0, activated_at = NULL
                    WHERE tenant_id IN (:tenant, :other)
                """), {"tenant": tenant, "other": other})
            key = "id" if table == "tenants" else "tenant_id"
            connection.execute(text(f"DELETE FROM {table} WHERE {key} IN (:tenant, :other)"),
                               {"tenant": tenant, "other": other})
        connection.execute(text("DELETE FROM user_identities WHERE id = ANY(:ids)"),
                           {"ids": list(tokens.values())})

    owner_cleanup.add("clean repository API test fixtures", cleanup)

    class TestTokenValidator:
        def validate(self, token: str) -> dict[str, str]:
            if token not in tokens:
                raise InvalidAccessToken("Invalid test token.")
            return {"iss": ISSUER, "sub": token}

    monkeypatch.setattr(dependencies, "get_settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr(dependencies, "create_session_factory", lambda: runtime)
    monkeypatch.setattr(dependencies, "get_access_token_validator", TestTokenValidator)
    upstream_a, upstream_b = init(tmp_path / "source-a"), init(tmp_path / "source-b")
    root = tmp_path / "repositories"
    root.mkdir(mode=0o700)
    suffix = "/technical-repositories"
    harness = Harness(TestClient(app), f"/api/v1/tenants/{tenant}{suffix}",
                      f"/api/v1/tenants/{other}{suffix}", admin, viewer, editor, inactive,
                      RepositoryActor(tenant, tokens[admin]), own, runtime,
                      LocalGitTransport({LOCATOR_A: upstream_a, LOCATOR_B: upstream_b}),
                      policy(tenant, other), upstream_a, upstream_b, root)
    harness.service()
    try:
        yield harness
    finally:
        app.dependency_overrides.pop(routes.get_technical_repository_service, None)


def test_distinct_occurrences_and_offline_restart(repos: Harness) -> None:
    path = "scope/source.json"
    commit_a = commit(repos.upstream_a, {path: RAW_CATALOG, "team": b"A"})
    commit_b = commit(repos.upstream_b, {path: RAW_CATALOG, "team": b"B"})
    a, b = repos.register(), repos.register(LOCATOR_B)
    hdr = auth(repos.viewer)
    assert repos.client.get(repos.base, headers=hdr).status_code == 200
    assert repos.client.get(a, headers=hdr).status_code == 200
    assert repos.status(a)["generation"] == 0
    assert repos.transport.calls == []
    assert repos.sync(a).status_code == repos.sync(b).status_code == 204
    clone_a = repos.root / str(repos.actor.tenant_id) / "technical" / a.rsplit("/", 1)[1]
    clone_b = repos.root / str(repos.actor.tenant_id) / "technical" / b.rsplit("/", 1)[1]
    assert clone_a != clone_b
    assert (clone_a / "scope/source.json").read_bytes() == RAW_CATALOG
    assert (clone_b / "scope/source.json").read_bytes() == RAW_CATALOG
    assert git(clone_a, "status", "--porcelain") == ""
    with repos.own() as session:
        assert session.scalar(text("""SELECT count(*) FROM technical_repository_catalogs
            WHERE tenant_id=:tenant AND (content IS NOT NULL OR storage_kind <> 'git')"""),
            {"tenant": repos.actor.tenant_id}) == 0
    assert git(repos.upstream_a, "rev-parse", REF) == commit_a
    assert git(repos.upstream_b, "rev-parse", REF) == commit_b
    for workspace in (repos.upstream_a, repos.upstream_b):
        assert git(workspace, "status", "--porcelain") == ""
        workspace.rename(workspace.with_name(workspace.name + "-offline"))
    repos.service(offline=True)
    left = repos.client.get(a + "/catalogs", headers=hdr).json()
    right = repos.client.get(b + "/catalogs", headers=hdr).json()
    assert left["source_id"] != right["source_id"]
    assert (left["visible"]["commit"], right["visible"]["commit"]) == (commit_a, commit_b)
    assert left["occurrences"][0]["raw_sha256"] == right["occurrences"][0]["raw_sha256"]
    offline = repos.sync(a)
    assert offline.status_code == 503
    assert offline.json()["detail"]["code"] == "LIVE_ACQUISITION_DISABLED"
    child = subprocess.run([sys.executable, "-c", """
from uuid import UUID
from os import environ
from app.api.technical_repository_routes import get_technical_repository_service
from app.application.git_repositories.technical_repository_service import RepositoryActor
service = get_technical_repository_service()
actor = RepositoryActor(UUID(environ['TEST_TENANT']), UUID(environ['TEST_ACTOR']))
assert not service._git.acquisition_available
print(service.catalogs(actor, UUID(environ['TEST_SOURCE'])).model_dump_json())
    """], check=True, capture_output=True, text=True, timeout=15, env=os.environ | {
        "DATABASE_URL": repos.runtime.kw["bind"].url.render_as_string(hide_password=False),
        "AUTH_MODE": "keycloak", "REPOSITORY_POLICY": repos.scope.model_dump_json(),
        "REPOSITORY_ROOT": str(repos.root),
        "TEST_TENANT": str(repos.actor.tenant_id), "TEST_ACTOR": str(repos.actor.user_id),
        "TEST_SOURCE": left["source_id"],
    })
    assert json.loads(child.stdout)["occurrences"] == left["occurrences"]
    response = repos.client.get(a + "/catalogs/original", headers=hdr,
                                params={"commit": commit_a, "path": path})
    assert response.status_code == 200 and response.content == RAW_CATALOG
    assert response.headers["Cache-Control"] == "no-store"
    assert repos.transport.calls == [(LOCATOR_A, REF), (LOCATOR_B, REF)]


def test_independent_grants_role_matrix_and_tenant_isolation(repos: Harness, monkeypatch) -> None:
    commit(repos.upstream_a, {"source.json": RAW_CATALOG})
    assert repos.client.get(repos.base).status_code == 401
    url = repos.register()
    for token, read in [(repos.viewer, 200), (repos.editor, 200), (repos.inactive, 403)]:
        hdr = auth(token)
        assert repos.client.get(url + "/catalogs", headers=hdr).status_code == read
        response = repos.client.post(repos.base, headers=hdr, json=registration(LOCATOR_B))
        assert response.status_code == 403
        assert repos.sync(url, token=token).status_code == 403
    cross = repos.other + "/" + url.rsplit("/", 1)[1]
    assert repos.client.get(cross + "/sync-status", headers=auth(repos.viewer)).status_code == 404
    assert repos.client.get(cross + "/catalogs", headers=auth(repos.admin)).status_code == 403
    assert repos.transport.calls == []
    monkeypatch.setitem(
        ROLE_PERMISSIONS, TenantRole.TENANT_ADMIN, frozenset({Permission.REPOSITORY_MANAGE}),
    )
    assert repos.client.put(url, headers=auth(repos.admin), json={
        "expected_version": 1, "name": "New name", "ref": REF, "roots": ["."],
    }).status_code == 200
    assert repos.sync(url).status_code == 403
    monkeypatch.setitem(
        ROLE_PERMISSIONS, TenantRole.TENANT_ADMIN, frozenset({Permission.REPOSITORY_SYNC}),
    )
    denied = repos.client.post(repos.base, headers=auth(repos.admin), json=registration(LOCATOR_B))
    assert denied.status_code == 403
    assert repos.sync(url).status_code == 204
    assert repos.client.get(url + "/sync-status", headers=auth(repos.admin)).status_code == 403
    assert repos.status(url)["generation"] == 1
    repos.service(scope=repos.scope.model_copy(update={"sources": ()}), offline=True)
    assert repos.client.get(repos.base, headers=auth(repos.viewer)).json() == []
    assert repos.client.get(url + "/sync-status", headers=auth(repos.viewer)).status_code == 403


def test_activation_is_all_or_nothing_reports_failures_and_denies_history(repos: Harness) -> None:
    broken = b'{"catalog":{"metadata":{"oscal-version":"1.1.2"}}}'
    first = commit(repos.upstream_a, {"a.json": RAW_CATALOG, "b.json": broken})
    url = repos.register()
    assert repos.sync(url).status_code == 422
    status = repos.status(url)
    assert status["generation"] == 0 and status["visible"] is None
    assert status["last_attempt"]["commit"] == first
    assert status["last_attempt"]["diagnostics"][0]["path"] == "b.json"
    good = commit(
        repos.upstream_a, {"ar.json": b'{"assessment-results":{"not-a-catalog":true}}'}, "b.json",
    )
    assert repos.sync(url).status_code == 204
    active = repos.status(url)["visible"]
    assert active["generation"] == 1 and active["commit"] == good
    clone = repos.root / str(repos.actor.tenant_id) / "technical" / url.rsplit("/", 1)[1]
    assert (clone / "a.json").read_bytes() == RAW_CATALOG
    assert repos.sync(url).status_code == 204
    reused = repos.status(url)
    assert reused["last_attempt"]["outcome"] == "reused"
    assert reused["visible"]["activated_at"] == active["activated_at"]
    shell = json.loads(RAW_CATALOG)
    shell["catalog"].pop("groups")
    shell_path = "nested/catalogs/shell/catalog.json"
    bad = commit(repos.upstream_a, {
        "nested/.trestle/.keep": b"", shell_path: json.dumps(shell).encode(),
    })
    assert repos.sync(url).status_code == 422
    status = repos.status(url)
    assert status["visible"]["commit"] == good and status["last_attempt"]["commit"] == bad
    assert (clone / "a.json").read_bytes() == RAW_CATALOG
    assert status["last_attempt"]["diagnostics"][0]["code"] == "CATALOG_SPLIT_UNSUPPORTED"
    next_pin = commit(repos.upstream_a, {"a.json": RAW_CATALOG + b"\n"}, shell_path)
    assert repos.sync(url).status_code == 204
    assert repos.status(url)["visible"]["commit"] == next_pin
    for candidate, path in [(good, "a.json"), (next_pin, "../a.json"), (next_pin, "ar.json")]:
        assert repos.client.get(url + "/catalogs/original", headers=auth(repos.viewer),
                                params={"commit": candidate, "path": path}).status_code == 404
    assert repos.client.get(url + "/history", headers=auth(repos.viewer)).status_code == 404
    assert repos.client.get(url + "/clone", headers=auth(repos.admin)).status_code == 404


def test_concurrent_refreshes_activate_only_newer_winner(repos: Harness) -> None:
    first = commit(repos.upstream_a, {"a.json": RAW_CATALOG})
    ready = Event()
    release = Event()
    waiting_started = Event()

    def after_pin(pin: str) -> None:
        if pin == first:
            ready.set()
            assert release.wait(15)

    url = repos.register()
    service = repos.service()
    original_start = service._start

    def observe_start(actor: RepositoryActor, source_id: UUID):
        result = original_start(actor, source_id)
        if ready.is_set():
            waiting_started.set()
        return result

    service._start = observe_start  # type: ignore[method-assign]
    repos.transport.after_pin = after_pin
    with ThreadPoolExecutor(max_workers=2) as threads:
        earlier = threads.submit(repos.sync, url)
        try:
            assert ready.wait(10)
            assert repos.status(url)["visible"] is None
            newer = commit(repos.upstream_a, {"a.json": RAW_CATALOG + b"\n", "b.json": RAW_CATALOG})
            waiting = threads.submit(repos.sync, url)
            assert waiting_started.wait(10)
        finally:
            release.set()
        assert earlier.result(timeout=15).status_code == 204
        assert waiting.result(timeout=15).status_code == 409
    assert repos.status(url)["visible"]["commit"] == first
    assert repos.sync(url).status_code == 204
    status = repos.status(url)
    assert status["generation"] == 2 and status["visible"]["commit"] == newer
    assert status["visible"]["catalog_count"] == 2 and status["last_attempt"]["commit"] == newer


@pytest.mark.parametrize("interruption", ["membership", "configuration", "deactivation"])
def test_refresh_rechecks_actor_and_registration_after_staging(
    repos: Harness, interruption: str,
) -> None:
    commit(repos.upstream_a, {"scope/a.json": RAW_CATALOG})
    url = repos.register()

    def after_pin(_: str) -> None:
        if interruption == "membership":
            repos.change_admin("viewer", "inactive")
        elif interruption == "configuration":
            response = repos.client.put(url, headers=auth(repos.admin), json={
                "expected_version": 1, "name": "Changed", "ref": REF, "roots": ["scope"],
            })
            assert response.status_code == 200
        else:
            assert repos.client.post(url + "/deactivate?expected_version=1",
                                     headers=auth(repos.admin)).status_code == 200

    repos.transport.after_pin = after_pin
    assert repos.sync(url).status_code == (403 if interruption == "membership" else 409)
    assert repos.status(url)["visible"] is None
    assert repos.status(url)["last_attempt"] is None


@pytest.mark.parametrize("interruption", ["cancelled", "error"])
def test_installation_rollback_after_technical_rows_are_flushed(
    repos: Harness, interruption: str,
) -> None:
    service = repos.service()
    source_id = UUID(repos.register().rsplit("/", 1)[1])
    commit(repos.upstream_a, {"a.json": RAW_CATALOG})
    cancelled = Event()

    def after_flush(session: Session, _) -> None:
        if not any(
            isinstance(row, TechnicalSourceRecord) and row.snapshot_id for row in session.dirty
        ):
            return
        if interruption == "cancelled":
            cancelled.set()
        else:
            raise RuntimeError("Injected installation failure")

    event.listen(repos.runtime.class_, "after_flush", after_flush)
    try:
        if interruption == "cancelled":
            with pytest.raises(RepositoryError, match="cancelled"):
                service.synchronize(repos.actor, source_id, cancelled=cancelled.is_set)
        else:
            with pytest.raises(RuntimeError, match="Injected installation failure"):
                service.synchronize(repos.actor, source_id)
    finally:
        event.remove(repos.runtime.class_, "after_flush", after_flush)
    assert service.status(repos.actor, source_id).visible is None
    with repos.own() as session:
        for table in ("technical_repository_catalogs", "technical_repository_snapshots"):
            assert session.scalar(text(f"SELECT count(*) FROM {table} WHERE source_id=:source_id"),
                                  {"source_id": source_id}) == 0


def test_quota_and_missing_retained_bytes_fail_closed(repos: Harness) -> None:
    pin = commit(repos.upstream_a, {"a.json": RAW_CATALOG})
    url = repos.register()
    repos.service(scope=policy(repos.actor.tenant_id, tenant_bytes=1))
    assert repos.sync(url).status_code == 422
    assert repos.status(url)["last_attempt"]["diagnostics"][0]["code"] == "REPOSITORY_STORAGE_LIMIT"
    repos.service()
    assert repos.sync(url).status_code == 204
    source_id = UUID(url.rsplit("/", 1)[1])
    statement = text("DELETE FROM technical_repository_catalogs WHERE source_id=:source_id")
    with pytest.raises(Exception, match="permission denied"):
        with repos.runtime.begin() as session:
            session.execute(statement, {"source_id": source_id})
    with repos.own.begin() as session:
        session.execute(statement, {"source_id": source_id})
    for subpath in ("/catalogs", "/sync-status", "/catalogs/original"):
        response = repos.client.get(url + subpath, headers=auth(repos.viewer),
                                    params={"commit": pin, "path": "a.json"})
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "REPOSITORY_INPUTS_UNAVAILABLE"
    assert repos.sync(url).status_code == 422


def test_scope_narrowing_and_deactivation_do_not_delete_or_repoint(repos: Harness) -> None:
    hdr = auth(repos.admin)
    url = repos.register()
    hidden = "outside/b.json"
    pin = commit(repos.upstream_a, {"scope/a.json": RAW_CATALOG, hidden: RAW_CATALOG})
    assert repos.sync(url).status_code == 204
    configuration = {"expected_version": 1, "ref": REF, "name": "Narrowed", "roots": ["scope"]}
    repoint = repos.client.put(url, headers=hdr, json=configuration | {"locator": LOCATOR_B})
    assert repoint.status_code == 422
    assert repos.client.put(url, headers=hdr, json=configuration).status_code == 200
    assert repos.status(url)["visible"] is None
    assert repos.sync(url).status_code == 204
    result = repos.client.get(url + "/catalogs", headers=auth(repos.viewer)).json()
    assert result["visible"]["commit"] == pin
    assert [item["path"] for item in result["occurrences"]] == ["scope/a.json"]
    assert repos.client.post(url + "/deactivate?expected_version=1", headers=hdr).status_code == 409
    assert repos.client.post(url + "/deactivate?expected_version=2", headers=hdr).status_code == 200
    assert repos.sync(url).status_code == 409 and len(repos.transport.calls) == 2
    assert repos.status(url)["visible"]["commit"] == pin
    assert repos.client.get(url + "/catalogs/original", headers=auth(repos.viewer),
                            params={"commit": pin, "path": hidden}).status_code == 404
    with repos.own() as session:
        assert session.scalar(text("""
            SELECT count(*) FROM technical_repository_catalogs WHERE tenant_id=:tenant
        """), {"tenant": repos.actor.tenant_id}) == 3


def test_two_refs_same_commit_reuse_first_pin_and_record_new_observation(repos: Harness) -> None:
    pin = commit(repos.upstream_a, {"catalog.json": RAW_CATALOG})
    git(repos.upstream_a, "branch", "release", pin)
    url = repos.register()
    assert repos.sync(url).status_code == 204
    first = repos.status(url)["visible"]
    changed = repos.client.put(url, headers=auth(repos.admin), json={
        "expected_version": 1, "name": "Team Catalogs", "roots": ["."],
        "ref": "refs/heads/release",
    })
    assert changed.status_code == 200
    assert repos.sync(url).status_code == 204
    result = repos.status(url)
    assert result["generation"] == 1
    assert result["visible"]["commit"] == pin
    assert result["visible"]["acquired_at"] == first["acquired_at"]
    assert result["last_attempt"]["outcome"] == "reused"
    assert result["last_attempt"]["requested_ref"] == "refs/heads/release"
    assert result["last_attempt"]["actor_id"] == str(repos.actor.user_id)
    with repos.own() as session:
        assert session.scalar(text("""SELECT count(*) FROM technical_repository_snapshots
            WHERE tenant_id=:tenant"""), {"tenant": repos.actor.tenant_id}) == 1


def test_unrelated_model_activates_zero_catalog_git_snapshot(repos: Harness) -> None:
    pin = commit(repos.upstream_a, {"ar.json": b'{"assessment-results":{"example":true}}'})
    url = repos.register()
    assert repos.sync(url).status_code == 204
    result = repos.client.get(url + "/catalogs", headers=auth(repos.viewer))
    assert result.status_code == 200
    assert result.json()["visible"]["commit"] == pin
    assert result.json()["visible"]["catalog_count"] == 0
    assert result.json()["occurrences"] == []
    with repos.own() as session:
        assert session.scalar(text("""SELECT content_storage FROM technical_repository_snapshots
            WHERE source_id=:source_id"""), {"source_id": UUID(url.rsplit("/", 1)[1])}) == "git"
        assert session.scalar(text("""SELECT count(*) FROM technical_repository_catalogs
            WHERE source_id=:source_id"""), {"source_id": UUID(url.rsplit("/", 1)[1])}) == 0
    assert repos.client.get(url + "/catalogs/original", headers=auth(repos.viewer),
                            params={"commit": pin, "path": "ar.json"}).status_code == 404


def test_missing_protected_pin_fails_closed_even_when_worktree_exists(repos: Harness) -> None:
    commit(repos.upstream_a, {"catalog.json": RAW_CATALOG})
    url = repos.register()
    assert repos.sync(url).status_code == 204
    clone = repos.root / str(repos.actor.tenant_id) / "technical" / url.rsplit("/", 1)[1]
    visible = repos.status(url)["visible"]
    assert (clone / "catalog.json").read_bytes() == RAW_CATALOG
    git(clone, "update-ref", "-d", f"refs/oscal/pins/{visible['commit']}")
    for endpoint, params in (("/sync-status", {}), ("/catalogs", {}),
                             ("/catalogs/original", {"commit": visible["commit"],
                                                      "path": "catalog.json"})):
        response = repos.client.get(url + endpoint, headers=auth(repos.viewer), params=params)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "REPOSITORY_INPUTS_UNAVAILABLE"


def test_post_commit_worktree_failure_keeps_visible_pin_and_repairs_on_retry(
    repos: Harness, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = commit(repos.upstream_a, {"catalog.json": RAW_CATALOG})
    url = repos.register()
    assert repos.sync(url).status_code == 204
    clone = repos.root / str(repos.actor.tenant_id) / "technical" / url.rsplit("/", 1)[1]
    updated = RAW_CATALOG + b"\n"
    second = commit(repos.upstream_a, {"catalog.json": updated})
    service = repos.service()
    advance = service._git.advance
    failed = False

    def interrupted(repository: Path, tree) -> None:
        nonlocal failed
        if not failed:
            failed = True
            (repository / ".git/oscal-current").unlink()
            (repository / "catalog.json").write_bytes(b"interrupted")
            raise OSError("Interrupted after commit")
        advance(repository, tree)

    monkeypatch.setattr(service._git, "advance", interrupted)
    response = repos.sync(url)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "REPOSITORY_WORKTREE_UNAVAILABLE"
    status = repos.status(url)
    assert status["visible"]["commit"] == second
    assert status["generation"] == 2
    assert status["last_attempt"]["outcome"] == "activated"
    assert repos.client.get(url + "/catalogs/original", headers=auth(repos.viewer),
                            params={"commit": second, "path": "catalog.json"}).content == updated
    assert repos.client.get(url + "/catalogs/original", headers=auth(repos.viewer),
                            params={"commit": first, "path": "catalog.json"}).status_code == 404
    assert (clone / "catalog.json").read_bytes() == b"interrupted"
    assert repos.sync(url).status_code == 204
    assert (clone / "catalog.json").read_bytes() == updated
    assert git(clone, "status", "--porcelain") == ""
    assert repos.status(url)["last_attempt"]["outcome"] == "reused"


def test_invalid_locators_do_not_echo_submitted_credentials(repos: Harness) -> None:
    malformed = registration("https://user:secret@git.example.test/team/oscal.git")
    response = repos.client.post(repos.base, headers=auth(repos.admin), json=malformed)
    assert response.status_code == 422 and "secret" not in response.text
    unapproved = registration("https://other.example.test/team/oscal.git")
    response = repos.client.post(repos.base, headers=auth(repos.admin), json=unapproved)
    assert response.status_code == 403
    assert repos.transport.calls == []


def test_occurrence_preserves_trestle_metadata_and_raw_bytes(repos: Harness) -> None:
    document = json.loads(RAW_CATALOG)
    document["catalog"]["metadata"].update({"version": "one\0two", "oscal-version": "1.2.1"})
    content = json.dumps(document).encode()
    path = "workspace/catalogs/team/catalog.json"
    pin = commit(repos.upstream_a, {path: content, "workspace/.trestle/.keep": b""})
    url = repos.register()
    assert repos.sync(url).status_code == 204
    headers = auth(repos.viewer)
    result = repos.client.get(url + "/catalogs", headers=headers).json()["occurrences"][0]
    assert result["document_version"] == "one\0two"
    assert result["validation"]["validator"] == "compliance-trestle"
    response = repos.client.get(url + "/catalogs/original", headers=headers,
                                params={"commit": pin, "path": path})
    assert response.status_code == 200 and response.content == content



