# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c1 unit evidence: actor kind, identity assurance and actor context types.

No database is used; PostgreSQL behaviour is covered by ``test_actor_identity_postgres`` and
``test_actor_context``.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.application.identity import IdentityService
from app.domain.identity.models import (
    TECHNICAL_ACTOR_ISSUER,
    ActorKind,
    IdentityAssurance,
    ReservedIdentityError,
    UserIdentity,
    is_reserved_technical_issuer,
)
from app.main import app
from app.persistence.actor_context import (
    OPERATION_LABEL_MAX_LENGTH,
    ActorContext,
    MalformedActorContext,
    validate_operation_label,
)
from app.persistence.command_boundary import CommandBoundary, CommandLimits
from app.persistence.database_roles import RUNTIME_TABLE_ACCESS

NOW = datetime.now(UTC)
RESERVED_VARIANTS = (
    TECHNICAL_ACTOR_ISSUER,
    "URN:collaborative-oscal:technical",
    "urn:Collaborative-OSCAL:Technical",
)


def _identity(**overrides: Any) -> UserIdentity:
    values: dict[str, Any] = {
        "id": uuid4(),
        "issuer": "https://issuer.example.test",
        "subject": "subject",
        "display_name": "Example",
        "email": None,
        "created_at": NOW,
        "updated_at": NOW,
        "actor_kind": ActorKind.HUMAN,
        "identity_assurance": IdentityAssurance.UNATTESTED,
    }
    values.update(overrides)
    return UserIdentity(**values)


# --- Domain invariants --------------------------------------------------------------------


def test_closed_value_sets() -> None:
    assert {kind.value for kind in ActorKind} == {"human", "technical"}
    assert {level.value for level in IdentityAssurance} == {"unattested", "distinct", "ambiguous"}


@pytest.mark.parametrize("issuer", RESERVED_VARIANTS)
def test_reserved_issuer_is_detected_case_insensitively(issuer: str) -> None:
    assert is_reserved_technical_issuer(issuer)


@pytest.mark.parametrize(
    "issuer", ["https://issuer.example.test", "urn:collaborative-oscal:technical2", ""]
)
def test_ordinary_issuers_are_not_reserved(issuer: str) -> None:
    assert not is_reserved_technical_issuer(issuer)


@pytest.mark.parametrize("issuer", RESERVED_VARIANTS)
def test_human_identity_cannot_use_the_reserved_issuer(issuer: str) -> None:
    with pytest.raises(ValueError, match="inconsistent"):
        _identity(issuer=issuer)


@pytest.mark.parametrize("issuer", ["https://issuer.example.test", RESERVED_VARIANTS[1]])
def test_technical_identity_requires_the_exact_reserved_issuer(issuer: str) -> None:
    with pytest.raises(ValueError, match="inconsistent"):
        _identity(issuer=issuer, actor_kind=ActorKind.TECHNICAL)


@pytest.mark.parametrize("assurance", [IdentityAssurance.DISTINCT, IdentityAssurance.AMBIGUOUS])
def test_technical_identity_carries_no_personal_assurance(assurance: IdentityAssurance) -> None:
    with pytest.raises(ValueError, match="no personal identity assurance"):
        _identity(
            issuer=TECHNICAL_ACTOR_ISSUER,
            subject="demo-seed",
            actor_kind=ActorKind.TECHNICAL,
            identity_assurance=assurance,
        )


def test_attested_distinct_person_is_an_input_fact_for_human_distinct_only() -> None:
    technical = _identity(
        issuer=TECHNICAL_ACTOR_ISSUER, subject="demo-seed", actor_kind=ActorKind.TECHNICAL
    )
    assert not technical.attested_distinct_person
    assert not _identity().attested_distinct_person
    assert not _identity(identity_assurance=IdentityAssurance.AMBIGUOUS).attested_distinct_person
    assert _identity(identity_assurance=IdentityAssurance.DISTINCT).attested_distinct_person


# --- Identity resolution service ----------------------------------------------------------


class _Repository:
    def __init__(self, result: UserIdentity | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = result

    def get_or_create(self, **kwargs: Any) -> UserIdentity:
        self.calls.append(kwargs)
        assert self.result is not None
        return self.result


@pytest.mark.parametrize("issuer", RESERVED_VARIANTS)
def test_resolution_rejects_reserved_issuer_before_persistence(issuer: str) -> None:
    repository = _Repository()
    with pytest.raises(ReservedIdentityError):
        IdentityService(repository).resolve_identity(
            issuer=issuer, subject="demo-seed", display_name=None, email=None
        )
    assert repository.calls == []


def test_resolution_rejects_a_technical_identity_returned_by_persistence() -> None:
    technical = _identity(
        issuer=TECHNICAL_ACTOR_ISSUER, subject="demo-seed", actor_kind=ActorKind.TECHNICAL
    )
    with pytest.raises(ReservedIdentityError):
        IdentityService(_Repository(technical)).resolve_identity(
            issuer="https://issuer.example.test", subject="s", display_name=None, email=None
        )


def test_resolution_passes_only_claims_and_never_assurance() -> None:
    identity = _identity()
    repository = _Repository(identity)
    resolved = IdentityService(repository).resolve_identity(
        issuer=identity.issuer, subject="subject", display_name="Example", email="e@x.test"
    )
    assert resolved == identity
    assert repository.calls == [
        {
            "issuer": identity.issuer,
            "subject": "subject",
            "display_name": "Example",
            "email": "e@x.test",
        }
    ]


@pytest.mark.parametrize("issuer", RESERVED_VARIANTS)
def test_api_authentication_rejects_reserved_issuer_without_database_access(
    monkeypatch: pytest.MonkeyPatch, issuer: str
) -> None:
    from app.api import dependencies

    class Validator:
        def validate(self, token: str) -> dict[str, Any]:
            return {"iss": issuer, "sub": "demo-seed", "name": "Seed"}

    def no_database() -> Any:
        raise AssertionError("A reserved issuer must be rejected before any database access.")

    monkeypatch.setattr(dependencies, "get_access_token_validator", lambda: Validator())
    monkeypatch.setattr(dependencies, "create_session_factory", no_database)
    response = TestClient(app).get("/api/v1/me", headers={"Authorization": "Bearer token"})
    assert response.status_code == 401
    assert response.json() == {"detail": "Invalid access token."}
    assert "technical" not in response.text.lower()


# --- Runtime privilege manifest -----------------------------------------------------------


def test_runtime_manifest_protects_classification_columns() -> None:
    access = RUNTIME_TABLE_ACCESS["user_identities"]
    for column in ("actor_kind", "identity_assurance", "issuer", "subject", "id"):
        assert column in access.protected_columns
        assert column not in access.update_columns
    assert "actor_kind" not in access.insert_columns
    assert "identity_assurance" not in access.insert_columns
    assert set(access.update_columns) == {"display_name", "email", "updated_at"}


# --- Actor context value object -----------------------------------------------------------


@pytest.mark.parametrize("label", ["implementations.update", "seed:demo.ai_governance", "a"])
def test_valid_operation_labels(label: str) -> None:
    assert validate_operation_label(label) == label


@pytest.mark.parametrize(
    "label",
    [
        "",
        "Implementations.update",
        "x'; RESET ALL; --",
        "op label",
        ".leading",
        "trailing.",
        "a" * (OPERATION_LABEL_MAX_LENGTH + 1),
        None,
        42,
    ],
)
def test_malformed_operation_labels_are_rejected(label: Any) -> None:
    with pytest.raises(MalformedActorContext):
        validate_operation_label(label)


@pytest.mark.parametrize(
    ("actor", "tenant"),
    [
        (UUID(int=0), uuid4()),
        (uuid4(), UUID(int=0)),
        (str(uuid4()), uuid4()),
        (uuid4(), None),
    ],
)
def test_actor_context_requires_non_nil_uuid_values(actor: Any, tenant: Any) -> None:
    with pytest.raises(MalformedActorContext):
        ActorContext(actor, tenant, "test.op")


def test_actor_context_is_immutable_and_relabels_without_changing_identity() -> None:
    context = ActorContext(uuid4(), uuid4(), "outer.op")
    nested = context.with_operation("inner.op")
    assert (nested.actor_id, nested.tenant_id, nested.operation) == (
        context.actor_id,
        context.tenant_id,
        "inner.op",
    )
    with pytest.raises(AttributeError):
        context.actor_id = uuid4()  # type: ignore[misc]
    with pytest.raises(MalformedActorContext):
        replace(context, operation="Bad Label")


def test_command_boundary_accepts_only_a_typed_actor_context() -> None:
    limits = CommandLimits(
        gate_timeout_ms=100,
        lock_timeout_ms=100,
        statement_timeout_ms=1_000,
        transaction_timeout_ms=1_000,
        max_attempts=1,
    )
    with pytest.raises(MalformedActorContext):
        CommandBoundary(
            lambda: None,  # type: ignore[arg-type,return-value]
            limits,
            actor_context={"actor_id": uuid4(), "tenant_id": uuid4(), "operation": "x"},  # type: ignore[arg-type]
        )


def test_demo_state_rejects_a_non_human_demo_identity() -> None:
    from types import SimpleNamespace

    from app.authentication import demo

    identity = SimpleNamespace(
        issuer=demo.DEMO_ISSUER,
        subject=demo.DEMO_SUBJECT,
        actor_kind=ActorKind.HUMAN.value,
        display_name=demo.DEMO_NAME,
        email=None,
    )
    tenant = SimpleNamespace(name=demo.DEMO_TENANT_NAME, slug=demo.DEMO_TENANT_SLUG)
    membership = SimpleNamespace(id=demo.DEMO_MEMBERSHIP_ID, role="catalog_editor", status="active")

    class _Session:
        def get(self, model: Any, key: Any) -> Any:
            return tenant if key == demo.DEMO_TENANT_ID else identity

        def scalar(self, statement: Any) -> Any:
            return membership

    assert demo.demo_state_valid(_Session())  # type: ignore[arg-type]
    identity.actor_kind = ActorKind.TECHNICAL.value
    assert not demo.demo_state_valid(_Session())  # type: ignore[arg-type]
