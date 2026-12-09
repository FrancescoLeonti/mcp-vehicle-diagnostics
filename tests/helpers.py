"""Helpers for the tests.

Reference files ("snapshots") record how the server behaves today.
Run ``UPDATE_SNAPSHOTS=1 pytest`` to rewrite them after an intended change;
the difference then shows up in git.
"""

from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path

SNAPSHOT_DIR = Path(__file__).parent / "snapshots"


def use_data_root(set_attr, root: Path) -> Path:
    """Point the server at ``root/work``. The only place that knows where the paths live.

    ``set_attr`` is ``monkeypatch.setattr`` in tests, plain ``setattr`` in a child process.
    """
    from vehicle_diagnostics import storage

    work = root / "work"
    set_attr(storage, "WORK_DIR", work)
    set_attr(storage, "DIAG_DIR", work / "diagnostic")
    set_attr(storage, "PROD_DIR", work / "manufactured")
    set_attr(storage, "HIST_DIR", work / "interventions")
    set_attr(storage, "NOTES_DIR", work / "notes")
    return work


# Day counts depend on today's date; they are stored as if today were REFERENCE_DAY.
REFERENCE_DAY = date(2026, 12, 5)


def check_snapshot(name: str, value) -> None:
    path = SNAPSHOT_DIR / f"{name}.json"
    text = json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if os.getenv("UPDATE_SNAPSHOTS") == "1":
        SNAPSHOT_DIR.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        return
    assert path.exists(), f"Missing {path.name}: run with UPDATE_SNAPSHOTS=1"
    assert json.loads(text) == json.loads(path.read_text(encoding="utf-8")), (
        f"Output differs from {path.name}"
    )


def day_shift() -> int:
    """Days between today and REFERENCE_DAY."""
    return (date.today() - REFERENCE_DAY).days


def at_reference_day(days: float) -> float:
    """Convert a 'days until today' value to its value on REFERENCE_DAY."""
    return round(days - day_shift(), 1)


def mask_today(text: str) -> str:
    """Replace today's date on the report lines that print it."""
    today = date.today().isoformat()
    return re.sub(
        rf"^(Report date:|Date:)(\s+){today}$", r"\1\2<TODAY>", text, flags=re.MULTILINE
    )


async def call(client, name: str, args: dict | None = None) -> dict:
    """Call a tool and return what travels on the wire: structured content, or the error text."""
    result = await client.call_tool(name, args or {}, raise_on_error=False)
    if result.is_error:
        return {"error": result.content[0].text}
    return result.structured_content


def as_set(items: list) -> list:
    """Order-free form of a list, for outputs whose order follows the file system."""
    return sorted(items, key=lambda x: json.dumps(x, sort_keys=True))
