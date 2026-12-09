"""Every text file is read and written as UTF-8, whatever the computer.

Without encoding="utf-8", Python on Windows uses another encoding (cp1252):
the consent page showed "â€”" for "—", and a note with "✓" could not be saved.
On Linux, where the CI runs, the default is UTF-8, so only these tests see it.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from helpers import call

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).parent.parent
SOURCES = sorted([*ROOT.glob("vehicle_diagnostics/*.py"), *ROOT.glob("scripts/*.py")])
TEXT_CALLS = {"read_text", "write_text", "open"}


def _calls_without_encoding(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if name in TEXT_CALLS and "encoding" not in {k.arg for k in node.keywords}:
            found.append(f"{path.relative_to(ROOT)}:{node.lineno} {name}")
    return found


def test_every_text_file_access_says_utf8():
    missing = [line for path in SOURCES for line in _calls_without_encoding(path)]
    assert missing == []


async def test_note_keeps_every_character(client, work_dir):
    content = "Pads worn ✓ — è più 🚗"
    args = {"title": "unicode_note", "content": content}
    assert "error" not in await call(client, "log_technical_note", args)
    saved = json.loads(
        (work_dir / "notes" / "unicode_note.json").read_text(encoding="utf-8")
    )
    assert saved["content"] == content
    text = (await client.read_resource("diagnostics://notes/unicode_note"))[0].text
    assert json.loads(text)["content"] == content


def test_consent_pages_keep_every_character():
    from vehicle_diagnostics.auth import _template

    consent, expired = _template("consent.html"), _template("consent_expired.html")
    assert "Ferus Diagnostics — Authorize access" in consent
    assert "🚗" in consent
    assert 'content: "✓ "' in consent
    assert "⚠" in expired
