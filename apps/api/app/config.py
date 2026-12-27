# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.application.git_repositories.repository_policy import RepositoryPolicy


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file="../../.env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    api_cors_origins: list[str] = ["http://localhost:3000"]
    auth_mode: Literal["keycloak", "demo"] = "keycloak"
    demo_auth_secret: str | None = Field(default=None, repr=False)
    database_url: str | None = None
    postgres_db: str | None = None
    postgres_user: str | None = None
    postgres_password: str | None = None
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    oidc_issuer_url: str | None = Field(default=None, max_length=2048)
    oidc_api_audience: str | None = Field(default=None, min_length=1, max_length=255)
    oidc_jwks_url: str | None = None
    oidc_allowed_algorithms: list[str] = ["RS256"]
    oidc_clock_skew_seconds: int = Field(default=30, ge=0, le=300)
    oidc_jwks_cache_seconds: int = Field(default=300, ge=1, le=3600)
    oidc_jwks_refresh_cooldown_seconds: int = Field(default=5, ge=0, le=60)
    oidc_http_timeout_seconds: float = Field(default=5, gt=0, le=30)
    oidc_access_token_profile: Literal["custom", "rfc9068"] = "custom"
    oidc_access_token_type_claim: str = Field(default="typ", min_length=1, max_length=255)
    oidc_access_token_type_value: str = Field(default="Bearer", min_length=1, max_length=255)
    api_page_size_default: int = Field(default=50, ge=1, le=500)
    api_page_size_max: int = Field(default=200, ge=1, le=500)
    repository_policy: RepositoryPolicy | None = None
    repository_root: Path | None = None
    governance_repository_root: Path | None = None
    catalog_import_max_input_bytes: int = Field(
        default=100 * 1024 * 1024,
        ge=1,
        le=100 * 1024 * 1024,
    )
    # Bounded command execution (ADR 0029 §10, D8). Interactive API commands:
    command_gate_timeout_ms: int = Field(default=10_000, ge=100, le=600_000)
    command_lock_timeout_ms: int = Field(default=5_000, ge=100, le=600_000)
    command_statement_timeout_ms: int = Field(default=30_000, ge=1_000, le=3_600_000)
    command_transaction_timeout_ms: int = Field(default=120_000, ge=1_000, le=3_600_000)
    command_max_attempts: int = Field(default=3, ge=1, le=5)
    # Operator CLI and seed commands (larger atomic batches, no interactive client waiting):
    batch_command_gate_timeout_ms: int = Field(default=120_000, ge=100, le=3_600_000)
    batch_command_statement_timeout_ms: int = Field(default=300_000, ge=1_000, le=3_600_000)
    batch_command_transaction_timeout_ms: int = Field(default=1_800_000, ge=1_000, le=7_200_000)

    @field_validator("repository_root", "governance_repository_root")
    @classmethod
    def validate_governance_root(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("The repository root must be absolute.")
        return value

    @model_validator(mode="after")
    def resolve_repository_root(self) -> Settings:
        if (self.repository_root is not None and self.governance_repository_root is not None
            and self.repository_root != self.governance_repository_root):
            raise ValueError("REPOSITORY_ROOT conflicts with GOVERNANCE_REPOSITORY_ROOT.")
        self.repository_root = self.repository_root or self.governance_repository_root
        return self

    @field_validator("oidc_issuer_url", "oidc_jwks_url")
    @classmethod
    def validate_oidc_urls(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parsed = urlsplit(value)
        local_hosts = {"localhost", "127.0.0.1", "::1"}
        if (
            parsed.scheme not in {"https", "http"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
            or (parsed.scheme != "https" and parsed.hostname not in local_hosts)
        ):
            raise ValueError("OIDC URLs must use HTTPS, except for loopback development URLs.")
        return value

    @field_validator("oidc_allowed_algorithms")
    @classmethod
    def validate_oidc_algorithms(cls, value: list[str]) -> list[str]:
        supported = {
            "RS256",
            "RS384",
            "RS512",
            "PS256",
            "PS384",
            "PS512",
            "ES256",
            "ES384",
            "ES512",
            "EdDSA",
        }
        if not value or len(value) != len(set(value)) or not set(value) <= supported:
            raise ValueError("Configure one or more supported asymmetric JWT algorithms.")
        return value

    @model_validator(mode="after")
    def validate_demo_auth(self) -> Settings:
        if self.auth_mode == "demo" and (
            self.demo_auth_secret is None
            or re.fullmatch(r"[0-9a-f]{64}", self.demo_auth_secret) is None
        ):
            raise ValueError("DEMO_AUTH_SECRET must be 32 random bytes encoded as lowercase hex.")
        return self

    @model_validator(mode="after")
    def validate_page_sizes(self) -> Settings:
        if self.api_page_size_default > self.api_page_size_max:
            raise ValueError("API_PAGE_SIZE_DEFAULT must not exceed API_PAGE_SIZE_MAX.")
        return self

    @model_validator(mode="after")
    def validate_command_bounds(self) -> Settings:
        for gate, statement, transaction in (
            (
                self.command_gate_timeout_ms,
                self.command_statement_timeout_ms,
                self.command_transaction_timeout_ms,
            ),
            (
                self.batch_command_gate_timeout_ms,
                self.batch_command_statement_timeout_ms,
                self.batch_command_transaction_timeout_ms,
            ),
        ):
            if not (gate < statement <= transaction and self.command_lock_timeout_ms < statement):
                raise ValueError(
                    "Command timeouts must satisfy gate < statement <= transaction and "
                    "lock < statement."
                )
        return self

    @model_validator(mode="after")
    def validate_custom_access_token_profile(self) -> Settings:
        reserved_claims = {
            "iss",
            "sub",
            "exp",
            "nbf",
            "aud",
            "iat",
            "jti",
            "nonce",
            "client_id",
        }
        if (
            self.oidc_access_token_profile == "custom"
            and self.oidc_access_token_type_claim in reserved_claims
        ):
            raise ValueError("Configure a provider-specific access-token discriminator claim.")
        return self

    def get_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        if not self.postgres_db or not self.postgres_user or not self.postgres_password:
            raise RuntimeError(
                "Configure DATABASE_URL or POSTGRES_DB, POSTGRES_USER, and POSTGRES_PASSWORD."
            )
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password,
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        ).render_as_string(hide_password=False)


@lru_cache
def get_settings() -> Settings:
    return Settings()
