# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from abc import ABC, abstractmethod

from app.application.validation.validator_service import ValidatorService
from app.infrastructure.git.git_adapter import GitAdapter


class GitRepositoryService(ABC):
    def __init__(self, git: GitAdapter, validator: ValidatorService) -> None:
        self._git = git
        self._validator = validator

    @property
    @abstractmethod
    def kind(self) -> str: ...
