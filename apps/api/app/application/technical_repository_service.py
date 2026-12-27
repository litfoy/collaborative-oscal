# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import BoundedSemaphore
from time import monotonic
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session, undefer

from app.application.git_adapter import AcquisitionError, GitAdapter
from app.application.git_repositories import GitRepositoryService
from app.application.repository_contracts import (
    CatalogOccurrence,
    RegisterSource,
    RepositoryCatalogs,
    RepositoryError,
    SourceSummary,
    SyncAttempt,
    SyncStatus,
    UpdateSource,
    VisiblePin,
)
from app.application.repository_policy import RepositoryPolicy, within
from app.application.repository_validator import (
    CandidateRejected,
    ValidatedCatalog,
    ValidatorService,
    diagnostic,
    manifest_digest,
    roots_digest,
)
from app.domain.identity.models import Permission
from app.persistence.actor_context import ActorContext
from app.persistence.command_boundary import (
    CommandAuthorizationDenied,
    CommandBoundary,
    CommandLimits,
    run_command,
    snapshot_read_transaction,
)
from app.persistence.repository_models import (
    TechnicalCatalogRecord,
    TechnicalSnapshotRecord,
    TechnicalSourceRecord,
)
from app.persistence.technical_repositories import (
    ROW_OVERHEAD,
    TechnicalRepositoryStore,
    unavailable,
)


@dataclass(frozen=True, slots=True)
class RepositoryActor:
    tenant_id: UUID
    user_id: UUID


Authorize = Callable[[Session, RepositoryActor, Permission], bool]
_READ = Permission.CATALOG_READ
_MANAGE = Permission.REPOSITORY_MANAGE
_SYNC = Permission.REPOSITORY_SYNC


def _stale() -> RepositoryError:
    return RepositoryError(409, "REPOSITORY_STALE", "The repository changed. Reload and retry.")


@dataclass(frozen=True, slots=True)
class SyncStart:
    source: SourceSummary
    generation: int


class TechnicalRepositoryService(GitRepositoryService):
    kind = "technical"

    def __init__(
        self, git: GitAdapter, validator: ValidatorService, policy: RepositoryPolicy | None,
        sessions: Callable[[], Session], command_limits: CommandLimits, authorize: Authorize,
    ) -> None:
        super().__init__(git, validator)
        self._policy = policy
        self._sessions = sessions
        self._command_limits = command_limits
        self._authorize = authorize
        self._acquisition_slots = BoundedSemaphore(policy.limits.concurrent if policy else 1)

    def _check_actor(
        self, session: Session, actor: RepositoryActor, permission: Permission,
    ) -> None:
        if not self._authorize(session, actor, permission):
            raise CommandAuthorizationDenied()

    @contextmanager
    def _read(
        self, actor: RepositoryActor, permission: Permission,
    ) -> Iterator[TechnicalRepositoryStore]:
        with snapshot_read_transaction(self._sessions) as session:
            self._check_actor(session, actor, permission)
            yield TechnicalRepositoryStore(session, actor.tenant_id)

    def _command[T](
        self, actor: RepositoryActor, permission: Permission, operation: str,
        apply: Callable[[TechnicalRepositoryStore], T],
    ) -> T:
        name = f"technical_repository.{operation}"
        boundary = CommandBoundary(
            self._sessions, self._command_limits, operation=name,
            authorize=lambda session: self._check_actor(session, actor, permission),
            actor_context=ActorContext(actor.user_id, actor.tenant_id, name),
        )

        def execute() -> T:
            with boundary.transaction() as session:
                return apply(TechnicalRepositoryStore(session, actor.tenant_id))

        return run_command(execute, limits=self._command_limits, name=name)

    def _approved(self, tenant_id: UUID, locator: str, roots: tuple[str, ...]) -> bool:
        return self._policy is not None and self._policy.permits(tenant_id, locator, roots)

    def _require_scope(self, tenant_id: UUID, locator: str, roots: tuple[str, ...]) -> None:
        if not self._approved(tenant_id, locator, roots):
            raise RepositoryError(
                403, "REPOSITORY_SCOPE_DENIED", "Repository scope is not approved.",
            )

    @staticmethod
    def _source(store: TechnicalRepositoryStore, source_id: UUID) -> TechnicalSourceRecord:
        source = store.source(source_id)
        if source is None:
            raise RepositoryError(404, "REPOSITORY_NOT_FOUND", "Repository not found.")
        return source

    def _read_source(
        self, store: TechnicalRepositoryStore, source_id: UUID,
    ) -> TechnicalSourceRecord:
        source = self._source(store, source_id)
        self._require_scope(store.tenant_id, source.locator, tuple(source.roots))
        return source

    def register(self, actor: RepositoryActor, request: RegisterSource) -> SourceSummary:
        def apply(store: TechnicalRepositoryStore) -> SourceSummary:
            self._require_scope(store.tenant_id, request.locator, request.roots)
            assert self._policy is not None
            sources = store.sources()
            if any(source.locator == request.locator for source in sources):
                raise RepositoryError(
                    409, "REPOSITORY_EXISTS", "This repository is already registered.",
                )
            if len(sources) >= self._policy.limits.sources_per_tenant:
                raise RepositoryError(
                    409, "REPOSITORY_STORAGE_LIMIT", "The tenant source limit is reached.",
                )
            source = TechnicalSourceRecord(
                tenant_id=store.tenant_id, id=uuid4(), locator=request.locator,
                name=request.name, ref=request.ref, roots=list(request.roots),
                active=True, version=1, generation=0,
            )
            store.session.add(source)
            return SourceSummary.model_validate(source, from_attributes=True)

        return self._command(actor, _MANAGE, "register", apply)

    def list_sources(self, actor: RepositoryActor) -> tuple[SourceSummary, ...]:
        with self._read(actor, _READ) as store:
            return tuple(SourceSummary.model_validate(source, from_attributes=True)
                         for source in store.sources()
                         if self._approved(store.tenant_id, source.locator, tuple(source.roots)))

    def inspect(self, actor: RepositoryActor, source_id: UUID) -> SourceSummary:
        with self._read(actor, _READ) as store:
            return SourceSummary.model_validate(
                self._read_source(store, source_id), from_attributes=True,
            )

    def update(
        self, actor: RepositoryActor, source_id: UUID, request: UpdateSource,
    ) -> SourceSummary:
        def apply(store: TechnicalRepositoryStore) -> SourceSummary:
            source = self._source(store, source_id)
            if source.version != request.expected_version:
                raise _stale()
            self._require_scope(store.tenant_id, source.locator, request.roots)
            scope_changed = (source.ref, tuple(source.roots)) != (request.ref, request.roots)
            if source.name != request.name or scope_changed:
                if scope_changed:
                    source.last_attempt = None
                source.name = request.name
                source.ref = request.ref
                source.roots = list(request.roots)
                source.version += 1
            return SourceSummary.model_validate(source, from_attributes=True)

        return self._command(actor, _MANAGE, "configure", apply)

    def deactivate(
        self, actor: RepositoryActor, source_id: UUID, expected_version: int,
    ) -> SourceSummary:
        def apply(store: TechnicalRepositoryStore) -> SourceSummary:
            source = self._source(store, source_id)
            if source.version != expected_version:
                raise _stale()
            if source.active:
                source.active = False
                source.version += 1
            return SourceSummary.model_validate(source, from_attributes=True)

        return self._command(actor, _MANAGE, "deactivate", apply)

    def _start(self, actor: RepositoryActor, source_id: UUID) -> SyncStart:
        with self._read(actor, _SYNC) as store:
            source = self._read_source(store, source_id)
            if not source.active:
                raise RepositoryError(409, "REPOSITORY_INACTIVE", "The repository is inactive.")
            summary = SourceSummary.model_validate(source, from_attributes=True)
            return SyncStart(summary, source.generation)

    def _visible(
        self, store: TechnicalRepositoryStore, source: TechnicalSourceRecord,
    ) -> tuple[VisiblePin | None, tuple[CatalogOccurrence, ...]]:
        snapshot = store.snapshot(source)
        if snapshot is None or not all(
            any(within(root, allowed) for allowed in source.roots) for root in snapshot.roots
        ):
            return None, ()
        self._require_scope(store.tenant_id, source.locator, tuple(snapshot.roots))
        if source.activated_at is None:
            raise unavailable()
        inventory = store.inventory(source, snapshot)
        return VisiblePin(
            generation=source.generation, commit=snapshot.commit,
            object_format=snapshot.object_format,
            ref=snapshot.ref, roots=tuple(snapshot.roots), manifest_sha256=snapshot.manifest_sha256,
            policy_version=snapshot.policy_version, acquired_at=snapshot.acquired_at,
            activated_at=source.activated_at, catalog_count=snapshot.catalog_count,
            age_seconds=max(0, int((datetime.now(UTC) - source.activated_at).total_seconds())),
        ), inventory

    def status(self, actor: RepositoryActor, source_id: UUID) -> SyncStatus:
        with self._read(actor, _READ) as store:
            source = self._read_source(store, source_id)
            visible, _ = self._visible(store, source)
            attempt = (
                SyncAttempt.model_validate(source.last_attempt) if source.last_attempt else None
            )
            return SyncStatus(
                source_id=source.id, generation=source.generation, visible=visible,
                last_attempt=attempt,
            )

    def catalogs(self, actor: RepositoryActor, source_id: UUID) -> RepositoryCatalogs:
        with self._read(actor, _READ) as store:
            source = self._read_source(store, source_id)
            visible, inventory = self._visible(store, source)
            return RepositoryCatalogs(source_id=source.id, visible=visible, occurrences=inventory)

    def original(self, actor: RepositoryActor, source_id: UUID, commit: str, path: str) -> bytes:
        with self._read(actor, _READ) as store:
            source = self._read_source(store, source_id)
            visible, inventory = self._visible(store, source)
            if (
                visible is not None and visible.commit == commit
                and any(item.path == path for item in inventory)
            ):
                record = store.session.get(
                    TechnicalCatalogRecord, (store.tenant_id, source.id, source.snapshot_id, path),
                )
                if record is None:
                    raise unavailable()
                return record.content
            raise RepositoryError(404, "REPOSITORY_CATALOG_NOT_FOUND", "Current Catalog not found.")

    def synchronize(
        self, actor: RepositoryActor, source_id: UUID, *,
        cancelled: Callable[[], bool] = lambda: False,
    ) -> None:
        start = self._start(actor, source_id)
        if not self._git.acquisition_available or self._policy is None:
            raise RepositoryError(503, "LIVE_ACQUISITION_DISABLED", "Live acquisition is disabled.")
        if not self._acquisition_slots.acquire(blocking=False):
            raise RepositoryError(
                503, "REPOSITORY_BUSY", "The acquisition concurrency limit is reached.",
            )
        started = monotonic()
        deadline = started + self._policy.limits.seconds
        commit = None
        try:
            self._check_cancelled(cancelled)
            # Re-read immediately before invoking acquisition. There is no open DB session in Git.
            if self._start(actor, source_id) != start:
                raise _stale()
            try:
                tree = self._git.prepare(
                    start.source.locator, start.source.ref, start.source.roots,
                    self._policy.limits, deadline,
                )
                commit = tree.commit
                self._check_cancelled(cancelled)
                catalogs = self._validator.validate(tree, self._policy.limits, deadline)
                self._check_cancelled(cancelled)
                self._activate(
                    actor, start, commit, tree.object_format, catalogs, started, cancelled,
                )
            except (AcquisitionError, CandidateRejected) as error:
                self._check_cancelled(cancelled)
                issues = (
                    error.issues if isinstance(error, CandidateRejected)
                    else (diagnostic(error.code, path=error.path),)
                )
                attempt = SyncAttempt(
                    outcome="failed", finished_at=datetime.now(UTC),
                    duration_ms=int((monotonic() - started) * 1000),
                    commit=commit, diagnostics=issues,
                )
                self._record_failure(actor, start, attempt, cancelled)
                raise RepositoryError(
                    422, "REPOSITORY_SYNC_FAILED",
                    "Candidate rejected. Authorized readers can inspect sync status.",
                ) from None
        finally:
            self._acquisition_slots.release()

    @staticmethod
    def _check_cancelled(cancelled: Callable[[], bool]) -> None:
        if cancelled():
            raise RepositoryError(
                409, "REPOSITORY_SYNC_CANCELLED", "Repository synchronization was cancelled.",
            )

    def _recheck(self, store: TechnicalRepositoryStore, start: SyncStart) -> TechnicalSourceRecord:
        source = self._read_source(store, start.source.id)
        if (
            not source.active or source.version != start.source.version
            or source.generation != start.generation
        ):
            raise _stale()
        return source

    def _record_failure(
        self, actor: RepositoryActor, start: SyncStart, attempt: SyncAttempt,
        cancelled: Callable[[], bool],
    ) -> None:
        def apply(store: TechnicalRepositoryStore) -> None:
            source = self._recheck(store, start)
            self._check_cancelled(cancelled)
            source.last_attempt = attempt.model_dump(mode="json")

        self._command(actor, _SYNC, "failure", apply)

    def _activate(
        self, actor: RepositoryActor, start: SyncStart, commit: str, object_format: str,
        catalogs: tuple[ValidatedCatalog, ...], started: float, cancelled: Callable[[], bool],
    ) -> None:
        assert self._policy is not None
        policy = self._policy

        def apply(store: TechnicalRepositoryStore) -> None:
            source = self._recheck(store, start)
            self._check_cancelled(cancelled)
            if monotonic() - started >= policy.limits.seconds:
                raise AcquisitionError("ACQUISITION_TIMEOUT")
            # The database owns both the original bytes and their visible binding. Do not
            # acknowledge installation on an asynchronous PostgreSQL commit.
            store.session.execute(text("SET LOCAL synchronous_commit = on"))
            roots = tuple(source.roots)
            entries = [item.manifest_entry for item in catalogs]
            if (len({entry[0] for entry in entries}) != len(entries) or any(
                not any(within(path, root) and path != root for root in roots)
                for path, _, _ in entries
            )):
                raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")
            for item in catalogs:
                item.check_integrity()
            total = sum(entry[1] for entry in entries)
            if (len(entries) > policy.limits.files or total > policy.limits.tree_bytes
                or any(size > policy.limits.file_bytes for _, size, _ in entries)):
                raise AcquisitionError("ACQUISITION_LIMIT")
            manifest = manifest_digest(source.locator, commit, object_format, roots, entries)
            roots_hash = roots_digest(roots)
            snapshot = store.find_pin(source.id, commit, roots_hash)
            usage = store.retained_usage()
            now = datetime.now(UTC)
            if snapshot is None:
                if usage + total + ROW_OVERHEAD * (len(entries) + 1) > policy.limits.tenant_bytes:
                    raise AcquisitionError("REPOSITORY_STORAGE_LIMIT")
                snapshot = TechnicalSnapshotRecord(
                    tenant_id=store.tenant_id, source_id=source.id, id=uuid4(), commit=commit,
                    object_format=object_format, ref=start.source.ref, roots=list(roots),
                    roots_sha256=roots_hash, manifest_sha256=manifest,
                    policy_version=policy.version,
                    acquired_at=now, acquired_by=actor.user_id,
                    catalog_count=len(entries), total_bytes=total,
                )
                store.session.add(snapshot)
                store.session.flush()
                store.session.add_all(TechnicalCatalogRecord(
                    tenant_id=store.tenant_id, source_id=source.id, snapshot_id=snapshot.id,
                    path=item.occurrence.path, byte_length=item.occurrence.byte_length,
                    raw_sha256=item.occurrence.raw_sha256,
                    occurrence=item.occurrence.model_dump(mode="json"),
                    content=item.content,
                ) for item in catalogs)
            else:
                if usage > policy.limits.tenant_bytes:
                    raise AcquisitionError("REPOSITORY_STORAGE_LIMIT")
                if snapshot.manifest_sha256 != manifest:
                    raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")
                records = store.session.scalars(store.catalog_query(snapshot).options(
                    undefer(TechnicalCatalogRecord.content)
                ))
                if {row.path: row.content for row in records} != {
                    item.occurrence.path: item.content for item in catalogs
                }:
                    raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE")
                try:
                    store.inventory(source, snapshot)
                except RepositoryError as error:
                    raise AcquisitionError(error.code) from None
            replaced = source.snapshot_id != snapshot.id
            if replaced:
                source.snapshot_id = snapshot.id
                source.activated_at = now
                source.generation += 1
            source.last_attempt = SyncAttempt(
                outcome="activated" if replaced else "reused", finished_at=now, commit=commit,
                duration_ms=int((monotonic() - started) * 1000),
            ).model_dump(mode="json")
            store.session.flush()
            self._check_cancelled(cancelled)
            if monotonic() - started >= policy.limits.seconds:
                raise AcquisitionError("ACQUISITION_TIMEOUT")

        self._command(actor, _SYNC, "activate", apply)





