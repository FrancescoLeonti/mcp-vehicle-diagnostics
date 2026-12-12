"""What each tool does to the saved data, declared to the client (MCP tool annotations).

A client can use these labels to ask the person before a change and let the
readings through. They are hints: the rules that protect the data are in the
tools. Every tool works only on the files of this server (``openWorldHint``).
"""

from __future__ import annotations

from mcp.types import ToolAnnotations

# Saves nothing.
READS = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
# Saves something new and keeps what was there.
ADDS = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
# Overwrites, moves or deletes what was there.
REPLACES = ToolAnnotations(
    readOnlyHint=False, destructiveHint=True, openWorldHint=False
)
