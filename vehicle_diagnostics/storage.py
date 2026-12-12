"""Where the data lives: seed and working copy, vehicle lookup, intervention history.

Other modules read the folder paths as ``storage.DIAG_DIR`` (not ``from storage import``),
so they always see the current value.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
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
    _clean_up_interrupted_saves()


def _clean_up_interrupted_saves() -> None:
    """Put the working copy in order if the server stopped in the middle of a save.

    A ``.partial`` file or folder never took its place: what it was replacing is
    still complete. A vehicle found in both folders had already passed: only
    removing the old copy was missing.
    """
    for partial in [*WORK_DIR.rglob("*.partial")]:
        logger.warning("Removing an interrupted save: %s", partial.name)
        if partial.is_dir():
            shutil.rmtree(partial)
        else:
            partial.unlink(missing_ok=True)
    for old in [*DIAG_DIR.iterdir()]:
        if (PROD_DIR / old.name / "diagnostic_report.json").exists():
            logger.warning("Completing an interrupted promotion: %s", old.name)
            shutil.rmtree(old)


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


def save_json(path: Path, data: dict, *, ensure_ascii: bool = True) -> None:
    """Write a data file whole or not at all.

    The text goes to a ``.partial`` file next to it, which then takes its place
    in one step. If the server stops halfway, the old file is still complete.
    """
    partial = path.with_name(path.name + ".partial")
    with partial.open("w", encoding="utf-8") as f:
        f.write(json.dumps(data, indent=2, ensure_ascii=ensure_ascii))
        f.flush()
        os.fsync(f.fileno())  # on the disk, not only in the system's memory
    os.replace(partial, path)


def move_to_manufactured(source: Path, report: dict, sales_record: dict) -> None:
    """Move a vehicle that passed from the diagnostic to the manufactured folder.

    The new folder is prepared aside and put in place in one step; only then the
    old one is removed. See _clean_up_interrupted_saves for a stop in between.
    """
    ready = WORK_DIR / f"{source.name}.partial"
    if ready.exists():
        shutil.rmtree(ready)
    ready.mkdir()
    save_json(ready / "diagnostic_report.json", report)
    save_json(ready / "sales_record.json", sales_record)
    target = PROD_DIR / source.name
    if target.exists():  # an earlier try could not remove the old folder
        # Moved aside whole: half a folder here would look like a vehicle that passed.
        aside = WORK_DIR / f"{source.name}.old.partial"
        if aside.exists():
            shutil.rmtree(aside)
        target.rename(aside)
        shutil.rmtree(aside)
    ready.rename(target)
    shutil.rmtree(source)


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
