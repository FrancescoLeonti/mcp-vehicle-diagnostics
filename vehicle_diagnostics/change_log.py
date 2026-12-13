"""The change log: one line for every change saved in the working copy.

``changes.jsonl`` holds one JSON object per line and only grows. A line is added
right after its change is saved, so every line is a change that really happened;
if the server stops exactly in between, that one line is missing.

The server knows the program that asked, not the person: the password is the same
for everyone, and the program's name is the one it declares.
"""

from __future__ import annotations

import codecs
import json
import logging
import os
from datetime import datetime
from io import FileIO
from pathlib import Path
from typing import Any

from fastmcp import Context

from vehicle_diagnostics import storage
from vehicle_diagnostics.models import Change

logger = logging.getLogger(__name__)


def _path() -> Path:
    return storage.WORK_DIR / "changes.jsonl"


def _program(ctx: Context) -> str | None:
    """Name the client gave when it connected, e.g. "claude-code 2.1.0"."""
    params = ctx.session.client_params
    if params is None:
        return None
    return f"{params.clientInfo.name} {params.clientInfo.version}"[:100]


def record_change(
    ctx: Context,
    tool: str,
    serial_number: str | None,
    *,
    before: dict[str, Any] | None,
    after: dict[str, Any],
    confirmed: bool = False,
) -> None:
    """Add a line. Call it under _file_io_lock, after the change is saved.

    The change is already saved: if the line cannot be written, the tool must not
    answer that it failed. The server log tells it.
    """
    line = json.dumps(
        {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "tool": tool,
            "serial_number": serial_number,
            "before": before,
            "after": after,
            "confirmed_by_person": confirmed,
            "program": _program(ctx),
        }
    )
    try:
        # Straight to the file, without a buffer: the line goes out in one piece.
        with FileIO(_path(), "a+") as f:
            # After a stop in the middle of a line, start a new one.
            if f.tell() > 0:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    line = "\n" + line
            f.write(line.encode("utf-8") + b"\n")
            os.fsync(f.fileno())
    except OSError as exc:
        logger.error("Change saved but not logged (%s): %s", exc, line.strip())


def read_changes(serial_number: str | None = None) -> list[Change]:
    """Every line, newest first; those of one vehicle if its serial is given.

    A line that is not a change (cut short, or edited by hand) is skipped."""
    if not _path().exists():
        return []
    changes = []
    # Some editors put an invisible mark (BOM) at the start of a file they save.
    log = _path().read_bytes().removeprefix(codecs.BOM_UTF8)
    for number, line in enumerate(log.splitlines(), start=1):
        try:
            change = Change.model_validate_json(line)
        except ValueError:
            logger.warning("Skipping unreadable line %d of the change log", number)
            continue
        if serial_number is None or change.serial_number == serial_number:
            changes.append(change)
    return changes[::-1]
