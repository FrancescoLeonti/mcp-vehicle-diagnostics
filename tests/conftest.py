"""Shared test setup.

Every test runs the server on a private copy of ``data/seed`` inside a
temporary folder, so ``data/work`` and the versioned seed are never touched.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastmcp import Client

# Authentication is decided at import time: keep it off here, test_http.py turns it on in a child process.
os.environ.pop("MCP_AUTH_TOKEN", None)

from helpers import use_data_root
from vehicle_diagnostics import server


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Private working copy of the seed data; returns its folder."""
    return use_data_root(monkeypatch.setattr, tmp_path)


@pytest.fixture
def app(work_dir: Path):
    return server.build_app()


@pytest.fixture
async def client(app):
    async with Client(app) as c:
        yield c
