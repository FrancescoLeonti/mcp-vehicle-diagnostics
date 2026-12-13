"""The documentation names only what the server offers, with the real arguments.

docs/tools.md lists every tool and prompt as ``name(arg, optional_arg?)``, the
effect of every tool and every resource by its address; the README gives the version and the totals, and names some of
them as examples; the walkthrough names tools in its second column. If the code and these files drift apart,
these tests fail.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vehicle_diagnostics import __version__

pytestmark = pytest.mark.anyio

ROOT = Path(__file__).resolve().parents[1]
TOOLS_MD = (ROOT / "docs" / "tools.md").read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")
WALKTHROUGH = (ROOT / "docs" / "walkthrough.md").read_text(encoding="utf-8")

SIGNATURE = re.compile(r"`(\w+)\(([^)]*)\)`")
ADDRESS = re.compile(r"^\| `(diagnostics://[^`]*)` \|", re.MULTILINE)
EFFECT = re.compile(r"^\| `(\w+)\([^)]*\)` \| (\w+) \|", re.MULTILINE)
README_ITEM = re.compile(r"`([a-z_]+(?:://[^`]*)?)`")
WALKTHROUGH_TOOL = re.compile(r"^\|[^|]*\| `(\w+)`", re.MULTILINE)
TOTALS = re.compile(
    r"(\d+) tools?, (\d+) resources?, (\d+) resource templates?,? and (\d+) prompts?"
)


def _section(title: str) -> str:
    """Text of docs/tools.md from '## title' to the next heading."""
    return TOOLS_MD.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def _signatures(text: str) -> dict[str, dict[str, bool]]:
    """{name: {argument: optional}} for every `name(args)` in the text."""
    found = {}
    for name, args in SIGNATURE.findall(text):
        names = [a.strip() for a in args.split(",") if a.strip()]
        found[name] = {a.rstrip("?"): a.endswith("?") for a in names}
    return found


async def test_tools_match_docs(client):
    tools = await client.list_tools()
    actual = {
        t.name: {
            arg: arg not in t.inputSchema.get("required", [])
            for arg in t.inputSchema.get("properties", {})
        }
        for t in tools
    }
    documented = _signatures(TOOLS_MD.split("\n## Resources\n", 1)[0])
    assert documented == actual


async def test_effects_match_docs(client):
    words = {(True, None): "reads", (False, False): "adds", (False, True): "replaces"}
    actual = {
        t.name: words[t.annotations.readOnlyHint, t.annotations.destructiveHint]
        for t in await client.list_tools()
    }
    assert dict(EFFECT.findall(TOOLS_MD)) == actual


async def test_prompts_match_docs(client):
    prompts = await client.list_prompts()
    actual = {
        p.name: {a.name: not a.required for a in p.arguments or []} for p in prompts
    }
    assert _signatures(_section("Prompts")) == actual


async def test_resources_match_docs(client):
    resources = await client.list_resources()
    templates = await client.list_resource_templates()
    actual = {str(r.uri) for r in resources} | {t.uriTemplate for t in templates}
    assert set(ADDRESS.findall(_section("Resources"))) == actual


def test_readme_states_the_version():
    stated = re.findall(r"\bversion (\d+\.\d+\.\d+)", README)
    assert stated
    assert set(stated) == {__version__}


async def test_readme_totals(client):
    match = TOTALS.search(README)
    assert match, "README must state the totals"
    actual = (
        len(await client.list_tools()),
        len(await client.list_resources()),
        len(await client.list_resource_templates()),
        len(await client.list_prompts()),
    )
    assert tuple(int(n) for n in match.groups()) == actual


async def test_readme_names_real_items(client):
    section = README.split("\n## Example\n", 1)[1].split("\n## How it works\n", 1)[0]
    cited = set(README_ITEM.findall(section))
    actual = (
        {t.name for t in await client.list_tools()}
        | {p.name for p in await client.list_prompts()}
        | {str(r.uri) for r in await client.list_resources()}
    )
    assert cited
    assert cited <= actual


async def test_walkthrough_names_real_tools(client):
    names = {t.name for t in await client.list_tools()}
    cited = set(WALKTHROUGH_TOOL.findall(WALKTHROUGH))
    assert cited
    assert cited <= names
