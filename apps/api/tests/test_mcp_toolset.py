"""Guard: MCP_TOOLSET=core (the default) lists only the core tools and refuses
the hidden ones; full lists everything. Agents and directory scorers both read
a 94-tool listing as noise, so the default surface stays small on purpose."""

from __future__ import annotations

import asyncio

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from app.config import get_settings
from app.mcp_server import CORE_TOOLS, mcp


def _names() -> set[str]:
    return {t.name for t in asyncio.run(mcp.list_tools())}


def test_core_is_the_default_and_every_core_tool_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    assert type(get_settings()).model_fields["mcp_toolset"].default == "core"
    monkeypatch.setattr(get_settings(), "mcp_toolset", "core")
    assert _names() == CORE_TOOLS


def test_full_lists_every_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "mcp_toolset", "full")
    names = _names()
    assert CORE_TOOLS < names
    assert {"cisa_kev", "deepstate_firms", "satnogs_observations"} <= names


def test_core_refuses_a_hidden_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "mcp_toolset", "core")
    with pytest.raises(ToolError, match="MCP_TOOLSET=full"):
        asyncio.run(mcp.call_tool("cisa_kev", {}))
