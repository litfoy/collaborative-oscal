# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from time import monotonic

from collaborative_oscal_oscal.repository_catalogs import (
    RepositoryCatalogDiscovery,
    parsed_catalog_sha256,
)

from app.application.git_adapter import AcquisitionError, PinnedTree
from app.application.repository_contracts import CatalogOccurrence, Diagnostic
from app.application.repository_policy import RepositoryLimits

_MESSAGES = {
    "CATALOG_JSON_REQUIRED": "Only complete single-file JSON Catalogs are supported.",
    "CATALOG_SPLIT_UNSUPPORTED": (
        "A Catalog shell or fragment layout is suspected; no assembly was attempted."
    ),
    "CATALOG_DISCOVERY_AMBIGUOUS": (
        "This file could not be classified safely as a complete Catalog or unrelated document."
    ),
    "CATALOG_DISCOVERY_DEPTH": "This file exceeds the JSON nesting limit for discovery.",
    "CATALOG_DISCOVERY_COMPLEXITY": "This Catalog exceeds the JSON complexity limit.",
    "UNSUPPORTED_OSCAL_VERSION": "The declared Catalog OSCAL version is not supported.",
    "DUPLICATE_CONTROL_ID": "The Catalog contains duplicate control identifiers.",
    "ACQUISITION_LIMIT": "The candidate exceeded an acquisition limit.",
    "ACQUISITION_TIMEOUT": "The candidate exceeded the acquisition time limit.",
    "GIT_OBJECTS_UNAVAILABLE": "The pinned Git objects are unavailable or unreadable.",
    "REPOSITORY_ROOT_MISSING": "A configured directory is missing from the pinned tree.",
    "UNSAFE_REPOSITORY_PATH": "The pinned tree contains an unsafe or ambiguous path.",
    "UNSAFE_REPOSITORY_ENTRY": (
        "The pinned tree contains a symlink, submodule or another unsupported entry."
    ),
    "GIT_LFS_UNSUPPORTED": "Git LFS pointers are not retrieved or treated as complete inputs.",
    "GIT_BLOB_INTEGRITY": "A blob did not match its Git identity.",
    "INVALID_COMMIT_PIN": "Acquisition did not return a full commit identity.",
    "UNSAFE_GIT_STAGING": "The isolated Git object store violated staging restrictions.",
    "REPOSITORY_STORAGE_LIMIT": "The tenant repository storage quota would be exceeded.",
    "REPOSITORY_INPUTS_UNAVAILABLE": "The retained inputs do not match the validated pin.",
}


def diagnostic(code: str, *, path: str | None = None) -> Diagnostic:
    return Diagnostic(
        code=code, message=_MESSAGES.get(code, "Catalog validation failed."), path=path,
    )


def roots_digest(roots: tuple[str, ...]) -> str:
    return _digest(roots)


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode("ascii")).hexdigest()


def manifest_digest(
    locator: str, commit: str, object_format: str, roots: tuple[str, ...],
    entries: Iterable[tuple[str, int, str]],
) -> str:
    # v1: single-file Catalogs have no required model fragments. Hrefs stay inert.
    return _digest(
        ("single-file-catalog-v1", locator, object_format, commit, roots, sorted(entries))
    )


@dataclass(frozen=True, slots=True)
class ValidatedCatalog:
    occurrence: CatalogOccurrence
    content: bytes

    @property
    def manifest_entry(self) -> tuple[str, int, str]:
        entry = self.occurrence
        return entry.path, entry.byte_length, entry.raw_sha256

    def check_integrity(self) -> None:
        entry = self.occurrence
        if len(self.content) != entry.byte_length or hashlib.sha256(self.content).hexdigest() != (
            entry.raw_sha256
        ):
            raise AcquisitionError("REPOSITORY_INPUTS_UNAVAILABLE", path=entry.path)


class CandidateRejected(Exception):
    def __init__(self, issues: tuple[Diagnostic, ...]) -> None:
        self.issues = issues
        super().__init__("Repository candidate rejected.")


class ValidatorService:
    def validate(
        self, tree: PinnedTree, limits: RepositoryLimits, deadline: float
    ) -> tuple[ValidatedCatalog, ...]:
        discovery = RepositoryCatalogDiscovery(tree.all_paths, tree.directories)
        results = []
        issues = []
        for path, content in sorted(tree.files.items()):
            started = monotonic()
            if started >= deadline:
                raise AcquisitionError("ACQUISITION_TIMEOUT")
            found = discovery.inspect(path, content, max_bytes=limits.file_bytes)
            duration = int((monotonic() - started) * 1000)
            if found.code:
                issues.append(diagnostic(found.code, path=path).model_copy(
                    update={"duration_ms": duration}
                ))
            elif found.validation:
                validation = found.validation.result
                codes = dict.fromkeys(error.code for error in validation.errors)
                checks: tuple[str, ...] = ("json", "oscal-version")
                if validation.valid or codes.keys() & {
                    "TRESTLE_MODEL_INVALID", "OSCAL_SCHEMA_INVALID", "CATALOG_INDEX_INVALID",
                    "DUPLICATE_CONTROL_ID",
                }:
                    checks += ("catalog-validation",)
                if validation.valid or codes.keys() & {
                    "CATALOG_INDEX_INVALID", "DUPLICATE_CONTROL_ID",
                }:
                    checks += ("catalog-index-integrity",)
                details = {
                    "validator": validation.validator_name,
                    "validator_version": validation.validator_version,
                    "duration_ms": duration,
                    "checks": checks,
                }
                if not validation.valid:
                    issues.extend(diagnostic(code, path=path).model_copy(update=details)
                                  for code in codes)
                else:
                    document = found.validation.document
                    assert document is not None and validation.declared_oscal_version is not None
                    catalog = document["catalog"]
                    metadata = catalog["metadata"]
                    results.append(ValidatedCatalog(CatalogOccurrence(
                        path=path,
                        document_uuid=_optional_string(catalog.get("uuid")),
                        oscal_version=validation.declared_oscal_version,
                        document_version=_optional_string(metadata.get("version")),
                        title=_preview_title(metadata.get("title")),
                        byte_length=len(content),
                        raw_sha256=hashlib.sha256(content).hexdigest(),
                        parsed_sha256=parsed_catalog_sha256(document),
                        validation=Diagnostic(
                            code="VALIDATED", message="Catalog validated.", path=path,
                            validator=validation.validator_name,
                            validator_version=validation.validator_version,
                            duration_ms=duration, checks=checks,
                        ),
                    ), content))
            if len(issues) >= 32:
                issues = issues[:32] + [Diagnostic(
                    code="DIAGNOSTICS_TRUNCATED", message="Further files were not checked."
                )]
                break
        if monotonic() >= deadline:
            raise AcquisitionError("ACQUISITION_TIMEOUT")
        if issues:
            raise CandidateRejected(tuple(issues))
        return tuple(results)


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _preview_title(value: object) -> str | None:
    return value[:512] if isinstance(value, str) else None


