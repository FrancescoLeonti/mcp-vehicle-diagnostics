"""Domain errors, serial number check, and their conversion to MCP tool errors."""

from __future__ import annotations

import inspect
import logging
import re
from functools import wraps

from fastmcp.exceptions import ToolError
from pydantic import ValidationError

# ---------------------------------------------------------------------------
# CUSTOM EXCEPTIONS
# ---------------------------------------------------------------------------


class DiagnosticsError(Exception):
    """Base exception for all diagnostics domain errors."""


class VehicleNotFoundError(DiagnosticsError):
    """Raised when a vehicle serial number does not exist."""

    def __init__(self, serial: str):
        self.serial = serial
        super().__init__(
            f"Vehicle '{serial}' not found in Diagnostic or Manufactured folders."
        )


class InvalidSerialError(DiagnosticsError):
    """Raised when a serial number does not match the expected format."""

    def __init__(self, serial: str):
        self.serial = serial
        super().__init__(
            f"Invalid serial '{serial}'. "
            "Expected format: 3 letters + 3 digits + 2 letters (e.g. FKZ125HZ)."
        )


class InvalidNoteTitleError(DiagnosticsError):
    """Raised when a note title could not be used safely as a file name."""

    def __init__(self, title: str):
        self.title = title
        super().__init__(
            f"Invalid note title '{title}'. "
            "Use 1 to 100 characters: letters A-Z or a-z, digits, '-' and '_'."
        )


def _validate_serial(serial: str) -> None:
    if not re.fullmatch(r"[A-Z]{3}[0-9]{3}[A-Z]{2}", serial):
        raise InvalidSerialError(serial)


def _validate_note_title(title: str) -> None:
    """The title becomes a file name: no dots, slashes or spaces can reach the path."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", title):
        raise InvalidNoteTitleError(title)


def _handle_domain_errors(func):
    """Decorator to convert domain errors to FastMCP ToolErrors."""

    @wraps(func)
    async def wrapper(*args, **kwargs):
        try:
            bound_args = inspect.signature(func).bind(*args, **kwargs)
            bound_args.apply_defaults()

            for name in ("serial_number", "serial_a", "serial_b"):
                serial = bound_args.arguments.get(name)
                # None means no vehicle (optional in log_technical_note); an empty
                # text is checked like any other and refused.
                if serial is not None:
                    _validate_serial(serial)

            return await func(*args, **kwargs)
        except DiagnosticsError as e:
            raise ToolError(str(e)) from None

    return wrapper


# ---------------------------------------------------------------------------
# SERVER LOG
# ---------------------------------------------------------------------------


class _RefusalsOnOneLine(logging.Filter):
    """fastmcp logs every tool error with its full traceback, refusals included.

    A refusal the server means (a ToolError, or arguments that fail validation)
    becomes one INFO line; any other exception is a bug and keeps its traceback.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        if isinstance(exc, ToolError | ValidationError):
            what = (
                record.getMessage()
                .replace("Error calling tool", "Refused: tool")
                .replace("Error validating tool", "Invalid arguments: tool")
            )
            record.msg, record.args = f"{what}: {str(exc).splitlines()[0]}", ()
            record.exc_info = record.exc_text = None
            record.levelno, record.levelname = logging.INFO, "INFO"
        return True


def log_refusals_on_one_line() -> None:
    """Install the filter on fastmcp's server logger, once."""
    log = logging.getLogger("fastmcp.server.server")
    if not any(isinstance(f, _RefusalsOnOneLine) for f in log.filters):
        log.addFilter(_RefusalsOnOneLine())
