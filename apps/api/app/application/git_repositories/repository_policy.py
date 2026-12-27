# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import ipaddress
import re
import unicodedata
from typing import Annotated
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
_URL_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_BRANCH_PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)


def https_locator(value: str) -> str:
    if len(value) > 512 or not value.isascii():
        raise ValueError("Use an exact public HTTPS Git repository URL.")
    parsed = urlsplit(value)
    host = parsed.netloc
    segments = parsed.path.removeprefix("/").split("/")
    if (
        not _HOST.fullmatch(host)
        or len(host) > 253
        or host.endswith((".local", ".localhost", ".internal", ".home.arpa"))
        or len(segments) < 2
        or any(not _URL_PART.fullmatch(part) or part.endswith(".") for part in segments)
        or value != f"https://{host}/{'/'.join(segments)}"
    ):
        raise ValueError("Use an exact public HTTPS Git repository URL.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return value
    raise ValueError("IP literals are not allowed.")


def safe_component(value: str) -> bool:
    return bool(
        value
        and len(value.encode("utf-8")) <= 255
        and value.casefold() not in {".", "..", ".git"}
        and not value.endswith((" ", "."))
        and not _DEVICE.fullmatch(value)
        and not any(c in '\\/%:~<>|?*"' or unicodedata.category(c).startswith("C") for c in value)
    )


def within(path: str, root: str) -> bool:
    return root == "." or path == root or path.startswith(root + "/")


def approved_roots(roots: tuple[str, ...]) -> tuple[str, ...]:
    if not 1 <= len(roots) <= 16 or any(
        len(root) > 512 or (root != "." and not all(map(safe_component, root.split("/"))))
        for root in roots
    ):
        raise ValueError("Use one to sixteen safe repository-relative directories (or '.').")
    ordered = tuple(sorted(roots))
    for index, root in enumerate(ordered):
        alias = unicodedata.normalize("NFC", root).casefold()
        if any(
            within(alias, unicodedata.normalize("NFC", other).casefold())
            or within(unicodedata.normalize("NFC", other).casefold(), alias)
            for other in ordered[:index]
        ):
            raise ValueError("Repository roots must be distinct and non-overlapping.")
    return ordered


def branch_ref(value: str) -> str:
    parts = value.removeprefix("refs/heads/").split("/")
    if (
        not value.startswith("refs/heads/")
        or len(value) > 192
        or ".." in value
        or any(
            not _BRANCH_PART.fullmatch(part) or part.endswith((".lock", ".")) for part in parts
        )
    ):
        raise ValueError("Use a full branch ref under refs/heads/.")
    return value


class SourceApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: UUID
    locator: str
    roots: tuple[str, ...]

    _locator = field_validator("locator")(https_locator)
    _roots = field_validator("roots")(approved_roots)


class RepositoryLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    seconds: Annotated[float, Field(gt=0, le=120)]
    concurrent: Annotated[int, Field(ge=1, le=4)]
    sources_per_tenant: Annotated[int, Field(ge=1, le=100)]
    objects: Annotated[int, Field(ge=2, le=4096)]
    files: Annotated[int, Field(ge=1, le=2048)]
    tree_depth: Annotated[int, Field(ge=1, le=32)]
    file_bytes: Annotated[int, Field(ge=1, le=8 * 1024 * 1024)]
    tree_bytes: Annotated[int, Field(ge=1, le=32 * 1024 * 1024)]
    transfer_bytes: Annotated[int, Field(ge=1, le=32 * 1024 * 1024)]
    tenant_bytes: Annotated[int, Field(ge=1, le=256 * 1024 * 1024)]


class RepositoryPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Annotated[str, Field(pattern=r"^[a-zA-Z0-9._-]{1,64}$")]
    sources: Annotated[tuple[SourceApproval, ...], Field(max_length=1000)]
    limits: RepositoryLimits

    @model_validator(mode="after")
    def distinct_sources(self) -> "RepositoryPolicy":
        keys = {(source.tenant_id, source.locator) for source in self.sources}
        if len(keys) != len(self.sources):
            raise ValueError("Duplicate repository approval.")
        return self

    def permits(self, tenant_id: UUID, locator: str, roots: tuple[str, ...]) -> bool:
        return any(
            approval.tenant_id == tenant_id
            and approval.locator == locator
            and all(any(within(root, allowed) for allowed in approval.roots) for root in roots)
            for approval in self.sources
        )

