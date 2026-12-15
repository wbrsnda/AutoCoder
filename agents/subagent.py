"""子 Agent：隔离上下文的任务执行与并行编排。

支持两种模式：
- 纯对话（不传 registry）：一次 LLM 调用返回结果；
- 工具循环（传 registry）：在 `max_steps` 内执行 tool_calls，经 Policy 门禁后
  调用 `core.ToolRegistry` 中的工具，直到模型给出最终回答或步数耗尽。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from autocoder.core.providers import Completion, LLMProvider


@dataclass
class SubagentSpec:
    name: str
    role_prompt: str
    tools: List[str] = field(default_factory=list)   # 为空 = 允许 registry 全部工具
    max_steps: int = 8


@dataclass
class SubagentResult:
    name: str
    status: str                 # completed | failed
    output: str = ""
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    tool_calls: int = 0
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.error is None


class SubagentRunner:
    def __init__(self, provider: LLMProvider, max_steps: int = 8,
                 timeout_s: float = 300.0, registry=None, policy=None,
                 tool_ctx=None):
        self.provider = provider
        self.max_steps = max_steps
        self.timeout_s = timeout_s
        self.registry = registry
        self.policy = policy
        self.tool_ctx = tool_ctx

    async def run(self, spec: SubagentSpec, task: str,
                  ctx: Optional[Dict[str, Any]] = None) -> SubagentResult:
        try:
            return await asyncio.wait_for(
                self._run_inner(spec, task, ctx), timeout=self.timeout_s
            )
        except asyncio.TimeoutError:
            return SubagentResult(name=spec.name, status="failed",
                                  error="子任务超时")
        except Exception as exc:  # noqa: BLE001
            return SubagentResult(name=spec.name, status="failed",
                                  error=f"{type(exc).__name__}: {exc}")

    async def _run_inner(self, spec: SubagentSpec, task: str,
                         ctx: Optional[Dict[str, Any]]) -> SubagentResult:
        messages: List[Any] = [
            SystemMessage(content=spec.role_prompt),
            HumanMessage(content=task),
        ]
        if ctx:
            messages.insert(1, SystemMessage(content=f"[CONTEXT] {ctx}"))
        steps = 0
        tool_calls = 0
        tin = tout = 0
        limit = max(1, min(spec.max_steps or self.max_steps, self.max_steps))

        while steps < limit:
            comp: Completion = await self.provider.ainvoke(messages)
            steps += 1
            tin += int(getattr(comp, "input_tokens", 0) or 0)
            tout += int(getattr(comp, "output_tokens", 0) or 0)

            calls = self._extract_calls(comp)
            if not calls or self.registry is None:
                return SubagentResult(
                    name=spec.name, status="completed",
                    output=str(comp.content or ""), steps=steps,
                    input_tokens=tin, output_tokens=tout, tool_calls=tool_calls,
                )

            messages.append(AIMessage(
                content=str(comp.content or ""),
                tool_calls=[{"name": c["name"], "args": c["args"], "id": c["id"]}
                            for c in calls],
            ))
            for call in calls:
                name, args, cid = call["name"], call["args"], call["id"]
                tool_calls += 1
                content = await self._invoke_tool(spec, name, args)
                messages.append(ToolMessage(content=content, tool_call_id=cid,
                                            name=name))

        return SubagentResult(
            name=spec.name, status="failed",
            error=f"达到步数上限（{limit}）", steps=steps,
            input_tokens=tin, output_tokens=tout, tool_calls=tool_calls,
        )

    @staticmethod
    def _extract_calls(comp) -> List[dict]:
        calls = getattr(comp, "tool_calls", None)
        if calls:
            return [
                {
                    "name": str(c.get("name") or ""),
                    "args": c.get("args") if isinstance(c.get("args"), dict) else {},
                    "id": str(c.get("id") or f"call_{i}"),
                }
                for i, c in enumerate(calls) if isinstance(c, dict)
            ]
        from autocoder.core.providers import _extract_tool_calls
        return _extract_tool_calls(getattr(comp, "raw", None))

    async def _invoke_tool(self, spec: SubagentSpec, name: str, args: dict) -> str:
        if spec.tools and name not in spec.tools:
            return f"Error: 工具 {name} 不在子 Agent 允许列表内"
        if not self.registry.has(name):
            return f"Error: 未注册的工具 {name}"
        if self.policy is not None:
            decision = await self.policy.check(name, args)
            if not decision.allowed:
                return f"Error: 安全策略拦截：{decision.reason}"
        try:
            from autocoder.core.tools import ToolContext
            ctx = self.tool_ctx or ToolContext()
            res = await self.registry.get(name).run(args, ctx)
            return str(res.content if res.success else (res.content or res.error))
        except Exception as exc:  # noqa: BLE001
            return f"{type(exc).__name__}: {exc}"

    async def run_parallel(self, jobs: Sequence[tuple]) -> List[SubagentResult]:
        """jobs: [(SubagentSpec, task, ctx), ...]，并发执行并汇总。"""
        return await asyncio.gather(*[
            self.run(spec, task, ctx) for (spec, task, ctx) in jobs
        ])


__all__ = ["SubagentSpec", "SubagentResult", "SubagentRunner"]
