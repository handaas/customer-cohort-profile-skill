"""Private task identifiers, contracts and safe local errors."""
from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from common import ROUTES as ROUTES, VIEWS as PAGE_VIEWS, SkillError, digest as digest

BASE_ROUTING_KEYS = ('identity', 'base', 'supplement')
VIEWS = frozenset(PAGE_VIEWS)
RUN_STATES = ('queued', 'running', 'partial', 'succeeded', 'failed', 'cancelled')
RUN_ERROR_CODES = (
    'invalid_argument', 'plan_hash_mismatch', 'plan_expired', 'plan_not_executable',
    'limit_exceeded', 'out_of_scope', 'roster_incomplete', 'no_applicable_subjects',
    'snapshot_not_found', 'snapshot_expired', 'cursor_invalid', 'run_not_found',
    'conflict', 'already_running', 'upstream_unavailable', 'upstream_schema_error',
    'invalid_response', 'partial_failure', 'billing_unknown', 'cancelled', 'internal_error',
)


class Fault(SkillError):
    """A safe public message and code, never an upstream payload or retry instruction."""

    retryable = False

    def __init__(
        self,
        code: str,
        message: str,
        *,
        billing_confirmed: bool = False,
        diagnostics: dict | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.billing_confirmed = bool(billing_confirmed)
        self.diagnostics = dict(diagnostics) if isinstance(diagnostics, dict) else None


def pack(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def uid(prefix: str) -> str:
    return prefix + '_' + secrets.token_hex(16)


def stable_id(prefix: str, *parts) -> str:
    return prefix + '_' + hashlib.sha256(pack(parts).encode()).hexdigest()[:32]


def later(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec='seconds').replace('+00:00', 'Z')


def now() -> str:
    return later(0)


@dataclass(frozen=True)
class Settings:
    db_path: Path
    tenant: str = 'local'
    live: bool = False
    plan_ttl: int = 900
    snapshot_ttl: int = 604800
