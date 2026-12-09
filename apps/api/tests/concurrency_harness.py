# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Backend-PID observation for direct-service concurrency tests (ADR 0029 29.1b).

A standalone service write must start on a fresh transaction (no SQL before the gate), so a
test can no longer run ``SELECT pg_backend_pid()`` on the worker Session before calling the
service. Instead it registers a one-shot ``after_begin`` listener that reads the backend PID
from the driver (psycopg ``info.backend_pid``, no SQL) when the service's command acquires
its connection, i.e. before the installation gate is requested.
"""

from __future__ import annotations

import time
from collections.abc import MutableMapping

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session


def record_backend_pid(session: Session, sink: MutableMapping[str, int], key: str) -> None:
    """Record the backend PID under ``key`` once ``session`` acquires its connection."""

    def _record(_session: Session, _transaction: object, connection) -> None:
        sink[key] = int(connection.connection.dbapi_connection.info.backend_pid)

    event.listen(session, "after_begin", _record, once=True)


def other_backend_pid(
    sink: MutableMapping[str, int], known: int, *, expected: int = 2, timeout: float = 5.0
) -> int:
    """Return the recorded PID that is not ``known`` once ``expected`` PIDs are recorded."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        others = [pid for pid in list(sink.values()) if pid != known]
        if len(sink) >= expected and others:
            return others[0]
        time.sleep(0.01)
    pytest.fail(f"No second backend PID was recorded within {timeout}s.")
