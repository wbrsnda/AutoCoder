"""统一工具协议与注册表。

契约：
- Tool 是异步的（IO / 子进程 / 网络），`run(args, ctx) -> ToolResult`。
- ToolResult 统一携带 success / error_kind / error / data / duration_ms。
- ToolRegistry 支持注册、发现、按名称/标签过滤（供 ContextGateway 复用）。
- 参数校验交给 ToolSpec（JSON Schema 风格），由 Harness 统一执行。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


class ToolErrorKind(str, Enum):
    VALIDATION = "validation"
    TIMEOUT = "timeout"
    PERMISSION = "permission"
    NOT_FOUND = "not_found"
    EXECUTION = "execution"
    UNKNOWN = "unknown"


@dataclass
class ToolResult:
    content: str = ""
    success: bool = True
    error_kind: Optional[str] = None
    error: Optional[str] = None
    data: Dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0

    @classmethod
    def ok(cls, content: str = "", **kw) -> "ToolResult":
        return cls(content=content, success=True, **kw)

    @classmethod
    def fail(cls, content: str = "", kind: ToolErrorKind = ToolErrorKind.EXECUTION,
             **kw) -> "ToolResult":
        return cls(content=content, success=False, error_kind=kind.value,
                   error=(content or "")[:500], **kw)


@dataclass
class ToolSpec:
    """工具元数据。params 为 JSON Schema 风格的参数定义列表。"""
    name: str
    description: str
    params: List[dict] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)

    def param_names(self) -> set:
        return {p.get("name") for p in self.params if isinstance(p, dict)}

    def required_params(self) -> set:
        return {p.get("name") for p in self.params
                if isinstance(p, dict) and p.get("required")}


@dataclass
class ToolContext:
    """工具执行上下文（沙箱 / 会话 / 预算）。"""
    workspace: str = "."
    session_id: str = ""
    sandbox: str = "workspace_write"
    timeout_s: float = 90.0
    metadata: Dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class Tool(Protocol):
    """工具协议。实现只需提供 spec 与 async run。"""

    @property
    def spec(self) -> ToolSpec:
        ...

    async def run(self, args: Dict[str, Any], ctx: ToolContext) -> ToolResult:
        ...


class ToolRegistry:
    """工具注册表：注册 / 发现 / 过滤。"""

    def __init__(self) -> None:
        self._tools: Dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        self._tools[tool.spec.name] = tool

    def unregister(self, name: str) -> None:
        self._tools.pop(name, None)

    def get(self, name: str) -> Optional[Tool]:
        return self._tools.get(name)

    def has(self, name: str) -> bool:
        return name in self._tools

    def list(self) -> List[Tool]:
        return list(self._tools.values())

    def specs(self) -> List[ToolSpec]:
        return [t.spec for t in self._tools.values()]

    def names(self) -> List[str]:
        return sorted(self._tools)

    def filter(self, names: Optional[List[str]] = None,
               tags: Optional[List[str]] = None) -> List[Tool]:
        tools = self.list()
        if names:
            wanted = set(names)
            tools = [t for t in tools if t.spec.name in wanted]
        if tags:
            wanted = set(tags)
            tools = [t for t in tools if wanted & set(t.spec.tags)]
        return tools

    def __len__(self) -> int:
        return len(self._tools)
