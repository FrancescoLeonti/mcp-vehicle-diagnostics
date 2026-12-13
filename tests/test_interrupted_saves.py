"""The server stops in the middle of a save: after a restart the data is in order.

Each tool that writes is run again and again, and "switched off" at its first
step on the disk, then at the second, and so on until it completes. After each
stop a new server starts on the same files: every file must be whole, the data
must be the one before or the one after the call, and every tool that only reads
must work.
"""

from __future__ import annotations

import json
import os
import shutil
from itertools import count
from pathlib import Path

import pytest
from fastmcp import Client
from test_robustness import OTHER, RED, UNSOLD, VALID

from helpers import call, use_data_root
from vehicle_diagnostics import server, storage

pytestmark = pytest.mark.anyio

YELLOW = "YLW002BB"
REPAIR = {
    "serial_number": YELLOW,
    "primary_area": "chassis",
    "actions_taken": ["Bleed the brakes"],
}

# Tool, vehicle, arguments, calls made before it.
SAVES = [
    ("log_intervention", RED, VALID["log_intervention"], []),
    ("update_diagnostic_parameters", RED, VALID["update_diagnostic_parameters"], []),
    ("record_repeat_reading", RED, VALID["record_repeat_reading"], []),
    (
        "confirm_repair_and_promote",
        YELLOW,
        {"serial_number": YELLOW},
        [("log_intervention", REPAIR)],
    ),
    ("register_sale", UNSOLD, VALID["register_sale"], []),
    ("log_technical_note", RED, VALID["log_technical_note"], []),
]


async def _accepts(message, response_type, params, context):
    """The person says yes to every form."""
    return {"confirm": True}


class SwitchedOff(Exception):
    """The computer is off: from here on nothing reaches the disk."""


def _half_written(fd: int) -> None:
    os.ftruncate(fd, os.fstat(fd).st_size // 2)


def _half_deleted(folder: Path) -> None:
    next(f for f in sorted(Path(folder).rglob("*")) if f.is_file()).unlink()


def _switch_off_at(patch: pytest.MonkeyPatch, step: int) -> list[int]:
    """Stop at the given step on the disk; returns the list of the steps reached."""
    reached: list[int] = []

    def stopping(real, halfway=None):
        def wrapper(*args, **kwargs):
            reached.append(len(reached) + 1)
            if len(reached) == step and halfway:
                halfway(*args)
            if len(reached) >= step:
                raise SwitchedOff
            return real(*args, **kwargs)

        return wrapper

    patch.setattr(os, "fsync", stopping(os.fsync, _half_written))
    patch.setattr(os, "replace", stopping(os.replace))
    patch.setattr(Path, "rename", stopping(Path.rename))
    patch.setattr(shutil, "rmtree", stopping(shutil.rmtree, _half_deleted))
    return reached


def _data(work: Path) -> dict[str, dict]:
    """Content of every file, without the time a note was written. Fails on half a file.

    The change log is left out: a stop right after a save can leave it without the
    last line, or with half of it. See test_change_log.py.
    """
    data = {}
    for path in work.rglob("*"):
        if path.is_file() and path.name != "changes.jsonl":
            content = json.loads(path.read_text(encoding="utf-8"))
            content.pop("created_at", None)
            data[path.relative_to(work).as_posix()] = content
    return data


def _start_server() -> Client:
    return Client(server.build_app(), elicitation_handler=_accepts)


async def _call_without_error(client: Client, tool: str, args: dict) -> None:
    out = await call(client, tool, args)
    assert "error" not in out, (tool, out)


@pytest.mark.parametrize(
    ("tool", "serial", "args", "first"), SAVES, ids=[s[0] for s in SAVES]
)
async def test_a_stop_never_damages_the_data(
    tmp_path, monkeypatch, tool, serial, args, first
):
    async def fresh_data(name: str) -> Path:
        (tmp_path / name).mkdir()
        work = use_data_root(monkeypatch.setattr, tmp_path / name)
        async with _start_server() as c:
            for earlier_tool, earlier_args in first:
                await _call_without_error(c, earlier_tool, earlier_args)
        return work

    work = await fresh_data("complete")
    before = _data(work)
    async with _start_server() as c:
        await _call_without_error(c, tool, args)
    after = _data(work)
    assert after != before

    for step in count(1):
        work = await fresh_data(f"stop_{step}")
        async with _start_server() as c:
            with monkeypatch.context() as patch:
                reached = _switch_off_at(patch, step)
                await call(c, tool, args)
        if len(reached) < step:
            break  # nothing left to interrupt: the call completed

        async with _start_server() as c:
            found = _data(work)
            assert found in (before, after), step
            folders = [
                folder
                for base in (storage.DIAG_DIR, storage.PROD_DIR)
                for folder in base.glob(f"*_{serial}")
            ]
            assert len(folders) == 1, step
            for t in await c.list_tools():
                if t.annotations.readOnlyHint:
                    valid = dict(VALID[t.name])
                    if "serial_number" in valid:
                        valid["serial_number"] = OTHER
                    await _call_without_error(c, t.name, valid)
            if found == before:
                await _call_without_error(c, tool, args)  # the person tries again
            assert _data(work) == after, step
    assert step > 2  # at least the write and the swap were interrupted


async def test_a_promotion_succeeds_while_the_old_folder_is_in_use(
    work_dir, monkeypatch
):
    """Another program has the old report open: Windows refuses to remove it. The
    vehicle used to stay FAIL, and what was saved on it was lost at the next start."""
    real = shutil.rmtree

    def refused(folder, *args, **kwargs):
        if Path(folder).parent == storage.DIAG_DIR:
            raise PermissionError("in use by another program")
        real(folder, *args, **kwargs)

    vehicle = {"serial_number": YELLOW}
    change = {
        "area": "chassis",
        "new_values": {"brake_pressure_bar": 105},
    } | vehicle
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", refused)
        async with _start_server() as c:
            await _call_without_error(c, "confirm_repair_and_promote", vehicle)
            assert len([*work_dir.glob(f"*/*_{YELLOW}")]) == 2
            after = _data(work_dir)
        async with _start_server() as c:  # still in use: the server starts all the same
            status = await call(c, "get_vehicle_status", vehicle)
            assert status["status"] == "PASS"
            again = await call(c, "confirm_repair_and_promote", vehicle)
            assert "already PASS" in again["error"]
            assert "error" in await call(c, "update_diagnostic_parameters", change)
            assert len((await call(c, "get_change_history", vehicle))["result"]) == 1
        assert _data(work_dir) == after

    storage.ensure_work_data()  # no longer in use
    [folder] = work_dir.glob(f"*/*_{YELLOW}")
    assert folder.parent == storage.PROD_DIR


def test_a_restore_is_whole_or_not_at_all(work_dir, monkeypatch):
    storage.ensure_work_data()
    seed = _data(work_dir)
    (work_dir / "notes" / "mine.json").write_text("{}")
    before = _data(work_dir)

    def in_use(*args):
        raise PermissionError("in use by another program")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", in_use)
        with pytest.raises(PermissionError):
            storage.reset_work_data()
    storage.ensure_work_data()
    assert _data(work_dir) == before

    for step in count(1):
        with monkeypatch.context() as patch:
            reached = _switch_off_at(patch, step)
            try:
                storage.reset_work_data()
            except SwitchedOff:
                pass
        storage.ensure_work_data()  # the next start
        assert _data(work_dir) in (before, seed), step
        if len(reached) < step:
            break
    assert _data(work_dir) == seed


async def test_a_note_is_never_replaced(client, work_dir):
    note = {"title": "Battery", "content": "first"}
    await _call_without_error(client, "log_technical_note", note)
    before = _data(work_dir)
    for title in ("Battery", "battery"):
        out = await call(
            client, "log_technical_note", {"title": title, "content": "second"}
        )
        assert "'Battery' already exists" in out["error"]
    assert _data(work_dir) == before
