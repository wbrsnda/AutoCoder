"""子 Agent：隔离上下文的任务执行与并行编排。

Phase 3 骨架：
- `SubagentRunner.run`：给定角色提示 + 任务，产出结构化结果。
- `run_parallel`：并发执行多个子任务并汇总（asyncio.gather）。
工具调用循环可在后续阶段接入 Harness（此处先打通编排与并发语义）。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from langchain_core.messages import HumanMessage, SystemMessage

from autocoder.core.providers import Completion, LLMProvider


@dataclass
class SubagentSpec:
    name: str
    role_prompt: str
    tools: List[str] = field(default_factory=list)
    max_steps: int = 8


@dataclass
class SubagentResult:
    name: str
    status: str                 # completed | failed
    output: str = ""
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.error is None


class SubagentRunner:
    def __init__(self, provider: LLMProvider, max_steps: int = 8,
                 timeout_s: float = 300.0):
        self.provider = provider
        self.max_steps = max_steps
        self.timeout_s = timeout_s

    async def run(self, spec: SubagentSpec, task: str,
                  ctx: Optional[Dict[str, Any]] = None) -> SubagentResult:
        messages: List[Any] = [
            SystemMessage(content=spec.role_prompt),
            HumanMessage(content=task),
        ]
        steps = 0
        tin = tout = 0
        try:
            async def _one() -> Completion:
                return await self.provider.ainvoke(messages)

            comp = await asyncio.wait_for(_one(), timeout=self.timeout_s)
            steps += 1
            tin += comp.input_tokens
            tout += comp.output_tokens
            return SubagentResult(
                name=spec.name, status="completed", output=comp.content,
                steps=steps, input_tokens=tin, output_tokens=tout,
            )
        except asyncio.TimeoutError:
            return SubagentResult(name=spec.name, status="failed",
                                  error="子任务超时", steps=steps,
                                  input_tokens=tin, output_tokens=tout)
        except Exception as exc:  # noqa: BLE001
            return SubagentResult(name=spec.name, status="failed",
                                  error=f"{type(exc).__name__}: {exc}",
                                  steps=steps, input_tokens=tin, output_tokens=tout)

    async def run_parallel(self, jobs: Sequence[tuple]) -> List[SubagentResult]:
        """jobs: [(SubagentSpec, task, ctx), ...]，并发执行并汇总。"""
        return await asyncio.gather(*[
            self.run(spec, task, ctx) for (spec, task, ctx) in jobs
        ])
