"""What the server offers: every tool, resource and prompt, with descriptions and schemas.

If a name, a description or a parameter changes, these tests fail.
"""

from __future__ import annotations

import inspect
import re

import pytest

from helpers import check_snapshot
from vehicle_diagnostics import __version__

pytestmark = pytest.mark.anyio


def _dump(items, fields):
    rows = [item.model_dump(mode="json", by_alias=True) for item in items]
    rows = [{k: row.get(k) for k in fields} for row in rows]
    return sorted(rows, key=lambda r: r[fields[0]])


async def test_the_server_introduces_itself_with_its_own_version(client):
    """It used to show the version of fastmcp."""
    server_info = client.initialize_result.serverInfo
    assert (server_info.name, server_info.version) == (
        "Ferus Vehicle Diagnostics",
        __version__,
    )


async def test_tools(client):
    tools = await client.list_tools()
    assert len(tools) == 23
    check_snapshot(
        "catalog_tools",
        _dump(
            tools, ["name", "description", "inputSchema", "outputSchema", "annotations"]
        ),
    )


async def test_tool_descriptions_reach_the_model_whole(app, client):
    """fastmcp keeps only the first text block of a docstring: a line ending in ':'
    followed by indented lines starts a new section, and the rest is dropped.
    Rules and examples written that way never reached the model."""
    for tool in await client.list_tools():
        doc = inspect.getdoc((await app.get_tool(tool.name)).fn)
        written = re.split(r"\n\s*Args:\s*\n", doc)[0].strip()
        assert tool.description.strip() == written, tool.name


async def test_resources(client):
    resources = await client.list_resources()
    templates = await client.list_resource_templates()
    assert len(resources) == 5
    assert len(templates) == 1
    check_snapshot(
        "catalog_resources",
        {
            "resources": _dump(resources, ["uri", "name", "description", "mimeType"]),
            "templates": _dump(
                templates, ["uriTemplate", "name", "description", "mimeType"]
            ),
        },
    )


async def test_prompts(client):
    prompts = await client.list_prompts()
    assert len(prompts) == 3
    check_snapshot(
        "catalog_prompts", _dump(prompts, ["name", "description", "arguments"])
    )
