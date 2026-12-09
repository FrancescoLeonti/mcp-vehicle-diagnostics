"""Where the data lives: seed and working copy, vehicle lookup, intervention history.

Other modules read the folder paths as ``storage.DIAG_DIR`` (not ``from storage import``),
so they always see the current value.
"""

from __future__ import annotations

import asyncio
import json
import logging
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# FILE SYSTEM PATHS
# All paths are resolved relative to the package root so the server works
# regardless of the working directory from which it is launched.
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).parent.parent  # project root
SEED_DIR = (
    BASE_DIR / "data" / "seed"
)  # starting data, versioned: the server never writes here
WORK_DIR = (
    BASE_DIR / "data" / "work"
)  # working copy, not versioned: every tool reads and writes here
DIAG_DIR = WORK_DIR / "diagnostic"  # vehicles currently in diagnostic (FAIL)
PROD_DIR = WORK_DIR / "manufactured"  # vehicles that passed diagnostic (PASS)
HIST_DIR = WORK_DIR / "interventions"  # resolved cases used for similarity search
NOTES_DIR = WORK_DIR / "notes"  # persistent technician notes
CRED_DIR = BASE_DIR / "credentials"  # OAuth state persistence


def ensure_work_data() -> None:
    """Create the working copy from the seed data if it does not exist yet.

    The copy is built under a temporary name and then renamed, so an
    interrupted copy is never mistaken for a complete one.
    """
    if not WORK_DIR.exists():
        partial = WORK_DIR.with_name("work.partial")
        if partial.exists():
            shutil.rmtree(partial)
        shutil.copytree(SEED_DIR, partial)
        partial.rename(WORK_DIR)
    for d in (DIAG_DIR, PROD_DIR, HIST_DIR, NOTES_DIR):
        d.mkdir(exist_ok=True)


def reset_work_data() -> None:
    """Throw away the working copy and start again from the seed data."""
    if WORK_DIR.exists():
        shutil.rmtree(WORK_DIR)
    ensure_work_data()


# Global lock to prevent race conditions during file writing
_file_io_lock = asyncio.Lock()

# ---------------------------------------------------------------------------
# FILE I/O HELPERS
# All vehicle data is stored as JSON files inside named subdirectories.
# Folder name convention: "{Model}_{SerialNumber}" (e.g. "Lepus_FKZ125HZ")
# ---------------------------------------------------------------------------


def _find_vehicle(serial: str) -> tuple[Path, dict] | tuple[None, None]:
    """Search the diagnostic and manufactured folders for a vehicle by serial number.

    Returns (folder_path, parsed_json) on success, (None, None) if not found.
    Folders are named "Model_Serial": the serial must equal the part after the
    last "_", so an empty or partial serial matches no folder.
    """
    if not serial:
        return None, None
    for base in (DIAG_DIR, PROD_DIR):
        for folder in base.iterdir():
            if folder.is_dir() and folder.name.rsplit("_", 1)[-1] == serial:
                f = folder / "diagnostic_report.json"
                if f.exists():
                    return folder, json.loads(f.read_text(encoding="utf-8"))
    return None, None


def _load_history() -> list[dict]:
    """Load the resolved cases (outcome PASS) from the interventions folder.

    A case is written when its vehicle is promoted to PASS. Any other record,
    and any file that cannot be read, is skipped with a warning in the log,
    so one damaged file does not stop the similarity search.
    """
    entries = []
    for f in HIST_DIR.glob("*_history.json"):
        try:
            entry = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Skipping unreadable case %s: %s", f.name, exc)
            continue
        if not isinstance(entry, dict) or entry.get("outcome") != "PASS":
            logger.warning("Skipping %s: not a resolved case", f.name)
            continue
        entries.append(entry)
    return entries
