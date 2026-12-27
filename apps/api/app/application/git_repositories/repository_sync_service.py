# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""One bounded refresh attempt; Git work is outside the PostgreSQL command gate."""

from collections.abc import Callable
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING
from uuid import UUID

from app.application.repository_contracts import RepositoryError, SyncAttempt
from app.application.validation.validator_service import CandidateRejected, diagnostic
from app.domain.identity.models import Permission
from app.infrastructure.git.git_adapter import AcquisitionError

if TYPE_CHECKING:
    from app.application.git_repositories.technical_repository_service import (
        RepositoryActor,
        TechnicalRepositoryService,
    )


class RepositorySyncService:
    def __init__(self, technical: "TechnicalRepositoryService") -> None:
        self._technical = technical

    def synchronize(self, actor: "RepositoryActor", source_id: UUID,
                    *, cancelled: Callable[[], bool]) -> None:
        service = self._technical
        start = service._start(actor, source_id)
        policy = service._policy
        if not service._git.acquisition_available or policy is None:
            raise RepositoryError(503, "LIVE_ACQUISITION_DISABLED", "Live acquisition is disabled.")
        if not service._acquisition_slots.acquire(blocking=False):
            raise RepositoryError(503, "REPOSITORY_BUSY", "The acquisition limit is reached.")
        started = monotonic()
        deadline = started + policy.limits.seconds
        commit = None
        try:
            service._check_cancelled(cancelled)
            if service._start(actor, source_id) != start:
                raise RepositoryError(
                    409, "REPOSITORY_STALE", "The repository changed. Reload and retry.",
                )
            try:
                with service._workspace.locked(actor.tenant_id, source_id,
                                               start.source.locator, create=True,
                                               deadline=deadline) as repo:
                    with service._read(actor, Permission.REPOSITORY_SYNC) as store:
                        source = service._recheck(store, start)
                        current = store.snapshot(source)
                        if current is not None and current.content_storage == "git":
                            service._git.recover(repo, current.commit, tuple(current.roots),
                                                 policy.limits)
                    tree = service._git.prepare_local(
                        repo, start.source.locator, start.source.ref, start.source.roots,
                        policy.limits, deadline,
                    )
                    commit = tree.commit
                    service._check_cancelled(cancelled)
                    catalogs = service._validator.validate(tree, policy.limits, deadline)
                    service._check_cancelled(cancelled)
                    service._git.protect(repo, commit)
                    service._activate(actor, start, commit, tree.object_format,
                                      catalogs, started, cancelled)
                    try:
                        service._git.advance(repo, tree)
                    except (AcquisitionError, OSError):
                        # PostgreSQL is already committed. Do not overwrite the successful
                        # observation with a failure or try to roll back the winning pin.
                        raise RepositoryError(
                            503, "REPOSITORY_WORKTREE_UNAVAILABLE",
                            "Pin activated; the local worktree requires recovery.",
                        ) from None
            except (AcquisitionError, CandidateRejected) as error:
                service._check_cancelled(cancelled)
                issues = (error.issues if isinstance(error, CandidateRejected)
                          else (diagnostic(error.code, path=error.path),))
                attempt = SyncAttempt(
                    outcome="failed", finished_at=datetime.now(UTC),
                    duration_ms=int((monotonic() - started) * 1000),
                    commit=commit, requested_ref=start.source.ref, actor_id=actor.user_id,
                    policy_version=policy.version, diagnostics=issues,
                )
                service._record_failure(actor, start, attempt, cancelled)
                raise RepositoryError(
                    422, "REPOSITORY_SYNC_FAILED",
                    "Candidate rejected. Authorized readers can inspect sync status.",
                ) from None
        finally:
            service._acquisition_slots.release()




