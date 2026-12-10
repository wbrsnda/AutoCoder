"""外部 MCP Client：接入任意 MCP Server，把其工具转为内核 `Tool`。

与 `mcp_server/mcp_server.py`（我们作为 Server 对外提供工具）相反，
这里是**消费方**：连接第三方 MCP Server（stdio），发现并调用其工具。

注意（重要）：MCP stdio 客户端的 anyio cancel scope 与进入它的任务绑定。
`connect()` 与 `close()` 应尽量在同一 asyncio 任务中调用；跨任务 close
可能抛 "Attempted to exit cancel scope in a different task"。
"""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from autocoder.core.tools import ToolContext, ToolResult


@dataclass
class MCPToolInfo:
    name: str
    description: str
    input_schema: dict


class MCPClient:
    def __init__(self, command: str, args: List[str], env: Optional[Dict[str, str]] = None,
                 name: str = "mcp-client"):
        self.name = name
        self.command = command
        self.args = list(args)
        self.env = env
        self._stack: Optional[AsyncExitStack] = None
        self._session = None

    async def connect(self) -> None:
        from mcp.client.stdio import StdioServerParameters, stdio_client
        from mcp.client.session import ClientSession

        params = StdioServerParameters(
            command=self.command, args=self.args, env=self.env,
        )
        self._stack = AsyncExitStack()
        transport = await self._stack.enter_async_context(stdio_client(params))
        self._session = await self._stack.enter_async_context(
            ClientSession(transport[0], transport[1])
        )
        await self._session.initialize()

    async def list_tools(self) -> List[MCPToolInfo]:
        if self._session is None:
            raise RuntimeError("MCPClient 未连接")
        res = await self._session.list_tools()
        out = []
        for t in res.tools:
            out.append(MCPToolInfo(
                name=t.name,
                description=(t.description or "").strip(),
                input_schema=getattr(t, "inputSchema", {}) or {},
            ))
        return out

    async def call(self, name: str, args: Dict[str, Any]) -> str:
        if self._session is None:
            raise RuntimeError("MCPClient 未连接")
        res = await self._session.call_tool(name, arguments=args or {})
        content = getattr(res, "content", res)
        if isinstance(content, list):
            return "".join(str(getattr(c, "text", c)) for c in content)
        return str(content)

    async def close(self) -> None:
        if self._stack is not None:
            try:
                await self._stack.aclose()
            except Exception:
                # 跨任务 cancel scope 关闭可能抛错；忽略，交由进程回收
                pass
            self._stack = None
            self._session = None

    async def __aenter__(self) -> "MCPClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> bool:
        await self.close()
        return False


class MCPToolAdapter:
    """把外部 MCP 工具包装为 `core.Tool`。"""

    def __init__(self, client: MCPClient, info: MCPToolInfo):
        self._client = client
        self._info = info
        self._params = []
        for pname, pdef in (info.input_schema.get("properties") or {}).items():
            self._params.append({
                "name": pname,
                "type": pdef.get("type", "any") if isinstance(pdef, dict) else "any",
                "required": pname in (info.input_schema.get("required") or []),
                "description": pdef.get("description", "") if isinstance(pdef, dict) else "",
            })

    @property
    def spec(self):
        from autocoder.core.tools import ToolSpec
        return ToolSpec(name=self._info.name, description=self._info.description,
                        params=self._params, tags=["mcp"])

    async def run(self, args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            content = await self._client.call(self._info.name, args)
            return ToolResult.ok(content)
        except Exception as exc:  # noqa: BLE001
            return ToolResult.fail(f"MCP 工具调用失败: {type(exc).__name__}: {exc}")

    @classmethod
    async def build_registry(cls, client: MCPClient):
        """发现外部 MCP 的全部工具并构建 Registry。"""
        from autocoder.core.tools import ToolRegistry
        reg = ToolRegistry()
        for info in await client.list_tools():
            reg.register(cls(client, info))
        return reg
