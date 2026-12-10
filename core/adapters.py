"""适配器：把既有实现接入内核契约。

- `LangChainToolAdapter`：langchain `@tool` / MCP 包装工具 → `core.Tool`
- `build_registry`：批量构建 `ToolRegistry`
- `OpenAIProviderFactory`：从 Config 构造多模型 / 主备 provider
"""
from __future__ import annotations

import time
from typing import Any, Iterable, List

from autocoder.core.providers import LangChainProvider
from autocoder.core.tools import (
    ToolContext, ToolErrorKind, ToolRegistry, ToolResult, ToolSpec,
)
from autocoder.harness.schema import infer_schema_from_langchain_tool


class LangChainToolAdapter:
    """把 langchain 工具（@tool / MCP 包装）适配为 core.Tool。"""

    def __init__(self, lc_tool: Any):
        self._tool = lc_tool
        schema = infer_schema_from_langchain_tool(lc_tool)
        self._spec = ToolSpec(
            name=schema.name,
            description=schema.description,
            params=[
                {"name": p.name, "type": p.type_name, "required": p.required,
                 "default": p.default, "description": p.description}
                for p in schema.params
            ],
            tags=list(getattr(lc_tool, "tags", None) or []),
        )

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        t0 = time.time()
        try:
            res = await self._tool.ainvoke(args)
            content = getattr(res, "content", res)
            if isinstance(content, list):
                content = "".join(
                    str(getattr(c, "text", c)) for c in content
                )
            return ToolResult.ok(str(content), duration_ms=(time.time() - t0) * 1000)
        except Exception as exc:  # noqa: BLE001
            return ToolResult.fail(
                f"{type(exc).__name__}: {exc}",
                ToolErrorKind.EXECUTION,
                duration_ms=(time.time() - t0) * 1000,
            )


def build_registry(tools: Iterable[Any]) -> ToolRegistry:
    """把一组工具（core.Tool 或 langchain 工具）注册到 Registry。"""
    registry = ToolRegistry()
    for tool in tools:
        if hasattr(tool, "spec") and hasattr(tool, "run"):
            registry.register(tool)
        else:
            registry.register(LangChainToolAdapter(tool))
    return registry


def providers_from_config(cfg=None):
    """从 Config 构造 Architect / Coder 两个 provider（可组合 Failover）。"""
    from autocoder.utils.config import Config
    cfg = cfg or Config
    from langchain_openai import ChatOpenAI

    arch = LangChainProvider(ChatOpenAI(
        model=cfg.ARCHITECT_MODEL, api_key=cfg.LLM_API_KEY,
        base_url=cfg.LLM_BASE_URL, temperature=0.1,
    ))
    coder = LangChainProvider(ChatOpenAI(
        model=cfg.CODER_MODEL, api_key=cfg.LLM_API_KEY,
        base_url=cfg.LLM_BASE_URL, temperature=0.0,
    ))
    return arch, coder
