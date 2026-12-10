"""MCP Client 适配层测试（用 mock client，不实际起子进程）。"""
from __future__ import annotations

import asyncio
import unittest

from autocoder.core.tools import ToolContext, ToolErrorKind
from autocoder.store.mcp_client import MCPToolAdapter, MCPToolInfo


class _MockMCP:
    def __init__(self):
        self.calls = []

    async def call(self, name, args):
        self.calls.append((name, args))
        return f"{name}:{args.get('x', 0)}"


class TestMCPToolAdapter(unittest.TestCase):
    def test_spec_and_run(self):
        info = MCPToolInfo(
            name="add_one",
            description="add one",
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "integer"}},
                "required": ["x"],
            },
        )
        adapter = MCPToolAdapter(_MockMCP(), info)
        self.assertEqual(adapter.spec.name, "add_one")
        self.assertIn("mcp", adapter.spec.tags)
        self.assertIn("x", adapter.spec.required_params())
        res = asyncio.run(adapter.run({"x": 41}, ToolContext()))
        self.assertTrue(res.success)
        self.assertEqual(res.content, "add_one:41")

    def test_run_failure(self):
        class _Bad:
            async def call(self, name, args):
                raise RuntimeError("boom")

        adapter = MCPToolAdapter(_Bad(), MCPToolInfo("t", "", {}))
        res = asyncio.run(adapter.run({}, ToolContext()))
        self.assertFalse(res.success)
        self.assertEqual(res.error_kind, ToolErrorKind.EXECUTION.value)

    def test_build_registry(self):
        class _Client:
            async def list_tools(self):
                return [MCPToolInfo("a", "", {}), MCPToolInfo("b", "", {})]

        reg = asyncio.run(MCPToolAdapter.build_registry(_Client()))
        self.assertEqual(reg.names(), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
