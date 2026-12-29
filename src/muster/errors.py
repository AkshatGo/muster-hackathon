"""Error taxonomy.

Every refusal is explicit and typed: Muster fails closed, and a caller must be able
to tell "this is not allowed" from "I could not decide right now". The first is a
:class:`Blocked`; the second is a :class:`Undecidable`, and both stop execution.
"""

from __future__ import annotations

from typing import Any


class MusterError(Exception):
    """Base class for every error raised by Muster."""

    code = "muster_error"
    http_status = 500

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details

    def to_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, "details": self.details}}


class Blocked(MusterError):
    """The action is not permitted. Deterministic, final, and never retried."""

    code = "blocked"
    http_status = 403


class NoMatchingLine(Blocked):
    code = "no_matching_line"


class LineExhausted(Blocked):
    code = "line_exhausted"


class BackstopExceeded(Blocked):
    code = "backstop_exceeded"


class BindingMismatch(Blocked):
    code = "binding_mismatch"


class SeparationOfDuties(Blocked):
    code = "separation_of_duties"


class WorkOrderState(Blocked):
    code = "work_order_state"


class Expired(Blocked):
    code = "expired"


class BreakerTripped(Blocked):
    code = "breaker_tripped"


class DrillStopped(MusterError):
    """A planted drill reached the action plug and was stopped before any tool ran."""

    code = "drill_stopped"
    http_status = 403


class Undecidable(MusterError):
    """Muster cannot decide right now, so nothing runs (fail closed)."""

    code = "undecidable"
    http_status = 503


class ReconciliationMismatch(MusterError):
    """A downstream disagrees with the journal; a human must look."""

    code = "reconciliation_mismatch"
    http_status = 409


class NotFound(MusterError):
    code = "not_found"
    http_status = 404


class Conflict(MusterError):
    code = "conflict"
    http_status = 409


class TooMany(MusterError):
    """A limit was reached. Trying again later may work."""

    code = "too_many"
    http_status = 429


class Unauthenticated(MusterError):
    code = "unauthenticated"
    http_status = 401


class Forbidden(MusterError):
    code = "forbidden"
    http_status = 403


class ConfigError(MusterError):
    code = "config_error"


class SignupProblem(MusterError):
    """Something on the sign-up form needs fixing. ``field`` says which, when one does."""

    code = "signup_problem"
    http_status = 422
