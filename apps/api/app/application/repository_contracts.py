# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field

Version = Annotated[int, Field(ge=1, le=2_147_483_647, strict=True)]
Generation = Annotated[int, Field(ge=0, le=2_147_483_647)]


class SourceSummary(BaseModel):
    id: UUID
    locator: str
    name: str
    ref: str
    roots: tuple[str, ...]
    active: bool
    version: Version


class Diagnostic(BaseModel):
    code: str
    message: str
    path: str | None = None
    validator: str | None = None
    validator_version: str | None = None
    duration_ms: int | None = None
    checks: tuple[str, ...] = ()


class SyncAttempt(BaseModel):
    outcome: Literal["activated", "reused", "failed"]
    finished_at: datetime
    duration_ms: int
    commit: str | None = None
    requested_ref: str | None = None
    actor_id: UUID | None = None
    policy_version: str | None = None
    diagnostics: tuple[Diagnostic, ...] = ()


class VisiblePin(BaseModel):
    generation: Generation
    commit: str
    object_format: str
    ref: str
    roots: tuple[str, ...]
    manifest_sha256: str
    policy_version: str
    acquired_at: datetime
    activated_at: datetime
    age_seconds: int
    catalog_count: int


class SyncStatus(BaseModel):
    source_id: UUID
    generation: Generation
    visible: VisiblePin | None = None
    last_attempt: SyncAttempt | None = None


class CatalogOccurrence(BaseModel):
    path: str
    model: Literal["catalog"] = "catalog"
    document_uuid: str | None
    oscal_version: str
    document_version: str | None
    title: str | None
    byte_length: int
    raw_sha256: str
    parsed_sha256: str
    validation: Diagnostic


class RepositoryCatalogs(BaseModel):
    source_id: UUID
    visible: VisiblePin | None
    occurrences: tuple[CatalogOccurrence, ...]


class RepositoryError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        super().__init__(message)

