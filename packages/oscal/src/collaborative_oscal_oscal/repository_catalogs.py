# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import json
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from trestle.common import const
from trestle.common.file_utils import is_valid_project_root

from collaborative_oscal_oscal.catalog_import import (
    _OSCAL_MODELS,
    CatalogInputFormat,
    CatalogValidationOutcome,
    _check_json_depth,
    _json_object,
    _reject_json_constant,
    validate_catalog_bytes,
)
from collaborative_oscal_oscal.catalog_index import canonical_json_sha256

_CATALOG_PARTS = frozenset({"metadata", "params", "controls", "groups", "back-matter"})
_SPLIT_SUFFIXES = {".json", ".yaml", ".yml", ".xml"}


@dataclass(frozen=True, slots=True)
class CatalogDiscovery:
    code: str | None = None
    validation: CatalogValidationOutcome | None = None


class RepositoryCatalogDiscovery:
    """Classify the bounded pin without invoking workspace loaders or following links."""

    def __init__(self, tree_paths: AbstractSet[str], directories: AbstractSet[str]) -> None:
        self.workspaces = {
            PurePosixPath(path).parent
            for path in directories
            if PurePosixPath(path).name == const.TRESTLE_CONFIG_DIR
        }
        # Native fragments can remain outside a selected root. Classify their names only.
        self.fragment_directories: set[PurePosixPath] = set()
        for value in tree_paths:
            path = PurePosixPath(value)
            if path.suffix.lower() not in _SPLIT_SUFFIXES:
                continue
            for parent in path.parents:
                part = parent.name
                if part in _CATALOG_PARTS or part == "catalog":
                    self.fragment_directories.add(parent.parent if part == "catalog" else parent)
            if path.stem in _CATALOG_PARTS:
                self.fragment_directories.add(path.parent)

    def _workspace_catalog(self, path: PurePosixPath) -> bool:
        for workspace in path.parents:
            if workspace in self.workspaces:
                parts = path.relative_to(workspace).parts
                return len(parts) >= 2 and parts[0] == const.MODEL_DIR_CATALOG
        return False

    def inspect(self, path: str, content: bytes, *, max_bytes: int) -> CatalogDiscovery:
        file = PurePosixPath(path)
        suffix = file.suffix.lower()
        trestle_catalog = self._workspace_catalog(file)
        catalog_name = file.stem.casefold() == "catalog"
        # Recognize objects by content, including extensionless or differently named files.
        start = content.removeprefix(b"\xef\xbb\xbf").lstrip()[:1]
        if start != b"{" and suffix in _SPLIT_SUFFIXES - {".json"}:
            if trestle_catalog or catalog_name:
                return CatalogDiscovery(code="CATALOG_JSON_REQUIRED")
            return CatalogDiscovery()
        if suffix != ".json" and start != b"{":
            return CatalogDiscovery(code="CATALOG_DISCOVERY_AMBIGUOUS" if catalog_name else None)
        try:
            text = content.decode("utf-8-sig")
            if not _check_json_depth(text, 64):
                return CatalogDiscovery(code="CATALOG_DISCOVERY_DEPTH")
            document = json.loads(
                text, object_pairs_hook=_json_object, parse_constant=_reject_json_constant
            )
        except (ValueError, RecursionError):
            # A malformed JSON candidate cannot reliably be excluded as an unrelated file.
            return CatalogDiscovery(code="CATALOG_DISCOVERY_AMBIGUOUS")
        if not isinstance(document, dict):
            contains_catalog = isinstance(document, list) and any(
                isinstance(value, dict) and "catalog" in value for value in document
            )
            return CatalogDiscovery(
                code="CATALOG_DISCOVERY_AMBIGUOUS"
                if trestle_catalog or catalog_name or contains_catalog else None,
            )
        if "catalog" not in document:
            if len((_OSCAL_MODELS | {"mapping-collection"}).intersection(document)) == 1:
                return CatalogDiscovery()
            if ((trestle_catalog or "catalog" in file.parts[:-1])
                and _CATALOG_PARTS.intersection(document)):
                return CatalogDiscovery(code="CATALOG_SPLIT_UNSUPPORTED")
            return CatalogDiscovery(code="CATALOG_DISCOVERY_AMBIGUOUS" if catalog_name else None)

        catalog = document["catalog"]
        if isinstance(catalog, dict) and (
            any(parent in self.fragment_directories for parent in (file.parent, file.with_suffix("")))
            or (trestle_catalog and not {"params", "controls", "groups"}.intersection(catalog))
        ):
            return CatalogDiscovery(code="CATALOG_SPLIT_UNSUPPORTED")

        # Bound model-validator work in addition to the pinned byte and depth caps.
        nodes: list[Any] = [document]
        count = 0
        while nodes:
            value = nodes.pop()
            count += 1
            if count > 100_000:
                return CatalogDiscovery(code="CATALOG_DISCOVERY_COMPLEXITY")
            if isinstance(value, dict):
                nodes.extend(value.values())
            elif isinstance(value, list):
                nodes.extend(value)
        return CatalogDiscovery(
            validation=validate_catalog_bytes(
                content, CatalogInputFormat.JSON, max_input_bytes=max_bytes
            ),
        )


def parsed_catalog_sha256(document: dict[str, Any]) -> str:
    return canonical_json_sha256(document)


def governance_layout() -> Mapping[str, bytes]:
    """The pinned Trestle init layout, without executing its CLI or loading a config."""
    return {
        f"{directory}/{const.TRESTLE_KEEP_FILE}": b""
        for directory in (const.TRESTLE_CONFIG_DIR, *const.MODEL_DIR_LIST)
    }


def is_governance_workspace(path: Path) -> bool:
    return is_valid_project_root(path) and all(
        (path / entry).is_file()
        and not (path / entry).is_symlink()
        and not (path / entry).parent.is_symlink()
        for entry in governance_layout()
    )


