"""Typed errors shared by every Forge package, serialised as `{code, message, details}`."""

from typing import Any, ClassVar


class ForgeError(Exception):
    """Base class. `details` must be JSON-serialisable."""

    code: ClassVar[str] = "ForgeError"

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class GateLocked(ForgeError):
    code = "GateLocked"


class ValidationFailed(ForgeError):
    code = "ValidationFailed"


class NotFound(ForgeError):
    code = "NotFound"


class Conflict(ForgeError):
    """The request refers to state that has since changed (HTTP 409)."""

    code = "Conflict"


class SimFailed(ForgeError):
    code = "SimFailed"


class SandboxViolation(ForgeError):
    code = "SandboxViolation"


class Cancelled(ForgeError):
    code = "Cancelled"
