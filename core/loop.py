"""Agent Loop：Observe → Plan → Act → Verify → Reflect。

Phase 1 先定义状态 / 策略 / 结果契约；具体循环由 `runtime` 编排，
既有 `agent/state_machine.py` 作为参考实现，后续包装进来。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class LoopPhase(str, Enum):
    OBSERVE = "observe"
    PLAN = "plan"
    ACT = "act"
    VERIFY = "verify"
    REFLECT = "reflect"
    DONE = "done"


@dataclass
class LoopState:
    """一次循环的实时状态。"""
    session_id: str = ""
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    step: int = 0
    phase: str = LoopPhase.OBSERVE.value
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    status: str = "running"          # running | completed | failed | interrupted
    messages: List[Any] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "turn_id": self.turn_id,
            "step": self.step,
            "phase": self.phase,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": self.cost_usd,
            "status": self.status,
        }


@dataclass
class LoopPolicy:
    """循环策略：步数 / 超时 / token / 成本。"""
    max_steps: int = 20
    timeout_s: float = 600.0
    max_tool_calls: Optional[int] = None
    max_input_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    max_cost_usd: Optional[float] = None

    def exhausted(self, state: LoopState) -> Optional[str]:
        if state.step >= self.max_steps:
            return f"步数上限（{state.step}/{self.max_steps}）"
        if self.max_tool_calls is not None and state.tool_calls >= self.max_tool_calls:
            return f"工具调用上限（{state.tool_calls}/{self.max_tool_calls}）"
        if self.max_input_tokens is not None and state.input_tokens >= self.max_input_tokens:
            return f"输入 token 上限（{state.input_tokens}/{self.max_input_tokens}）"
        if self.max_output_tokens is not None and state.output_tokens >= self.max_output_tokens:
            return f"输出 token 上限（{state.output_tokens}/{self.max_output_tokens}）"
        if self.max_cost_usd is not None and state.cost_usd >= self.max_cost_usd:
            return f"成本上限（${state.cost_usd:.4f}/${self.max_cost_usd:.4f}）"
        return None


@dataclass
class StepRecord:
    """单步轨迹记录（供回放 / 评测）。"""
    index: int
    phase: str
    thought: str = ""
    tool_name: str = ""
    tool_args: Dict[str, Any] = field(default_factory=dict)
    tool_result: str = ""
    success: bool = True
    duration_ms: float = 0.0
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "index": self.index, "phase": self.phase, "thought": self.thought,
            "tool_name": self.tool_name, "tool_args": self.tool_args,
            "tool_result": self.tool_result[:2000], "success": self.success,
            "duration_ms": self.duration_ms, "ts": self.ts,
        }


@dataclass
class LoopResult:
    status: str
    message: str = ""
    steps: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    trace: List[StepRecord] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.error is None


class AgentLoop:
    """通用工具调用循环：Observe → Plan(LLM) → Act(Tool) → Verify/Reflect。

    与具体 UI / LangGraph 无关：只依赖 `LLMProvider`、`ToolRegistry`、
    `LoopPolicy`（预算）与可选的 `PolicyEngine`（审批门禁）。
    每次工具执行都会写入 `LoopResult.trace`，便于回放 / 评测。
    """

    def __init__(
        self,
        provider,
        registry=None,
        policy=None,
        loop_policy: Optional[LoopPolicy] = None,
        tool_ctx=None,
        timeout_s: Optional[float] = None,
        on_event=None,
    ) -> None:
        self.provider = provider
        self.registry = registry
        self.policy = policy
        self.loop_policy = loop_policy or LoopPolicy()
        self.tool_ctx = tool_ctx
        self.timeout_s = timeout_s or self.loop_policy.timeout_s
        self.on_event = on_event

    def _emit(self, etype: str, **payload) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"type": etype, "payload": payload})
        except Exception:
            pass

    async def run(
        self,
        prompt: str,
        *,
        system: str = "",
        messages: Optional[List[Any]] = None,
        thread_id: str = "",
    ) -> LoopResult:
        import asyncio

        from langchain_core.messages import (
            AIMessage, HumanMessage, SystemMessage, ToolMessage,
        )

        from autocoder.core.tools import ToolContext, ToolErrorKind, ToolResult

        t0 = time.time()
        state = LoopState(session_id=thread_id)
        convo: List[Any] = list(messages or [])
        if system:
            convo.insert(0, SystemMessage(content=system))
        convo.append(HumanMessage(content=prompt))
        trace: List[StepRecord] = []
        ctx = self.tool_ctx or ToolContext()

        def _result(status: str, message: str = "", error: Optional[str] = None) -> LoopResult:
            return LoopResult(
                status=status, message=message, steps=state.step,
                tool_calls=state.tool_calls, input_tokens=state.input_tokens,
                output_tokens=state.output_tokens,
                duration_ms=int((time.time() - t0) * 1000),
                trace=trace, error=error,
            )

        self._emit("loop_started", thread_id=thread_id, prompt=prompt)

        while True:
            reason = self.loop_policy.exhausted(state)
            if reason:
                self._emit("loop_failed", error=reason)
                return _result("failed", error=f"预算耗尽：{reason}")

            state.step += 1
            state.phase = LoopPhase.PLAN.value
            try:
                comp = await asyncio.wait_for(
                    self.provider.ainvoke(convo), timeout=self.timeout_s
                )
            except asyncio.TimeoutError:
                return _result("failed", error=f"LLM 调用超时（{self.timeout_s}s）")
            except Exception as exc:  # noqa: BLE001
                return _result("failed", error=f"{type(exc).__name__}: {exc}")

            state.input_tokens += int(getattr(comp, "input_tokens", 0) or 0)
            state.output_tokens += int(getattr(comp, "output_tokens", 0) or 0)
            state.messages = convo

            tool_calls = self._extract_calls(comp)
            if not tool_calls:
                state.phase = LoopPhase.DONE.value
                state.status = "completed"
                self._emit("loop_completed", message=str(comp.content or ""))
                return _result("completed", message=str(comp.content or ""))

            state.phase = LoopPhase.ACT.value
            convo.append(AIMessage(
                content=str(getattr(comp, "content", "") or ""),
                tool_calls=[
                    {"name": tc["name"], "args": tc["args"], "id": tc["id"]}
                    for tc in tool_calls
                ],
            ))

            for tc in tool_calls:
                name, args, call_id = tc["name"], tc["args"], tc["id"]
                call_t0 = time.time()
                result = await self._run_tool(name, args, ctx, ToolResult, ToolErrorKind)
                state.tool_calls += 1
                duration_ms = (time.time() - call_t0) * 1000
                trace.append(StepRecord(
                    index=state.tool_calls, phase=LoopPhase.ACT.value,
                    tool_name=name, tool_args=args,
                    tool_result=result.content[:2000], success=result.success,
                    duration_ms=duration_ms,
                ))
                self._emit(
                    "tool_call_finished", tool_name=name, args=args,
                    success=result.success, content=result.content[:2000],
                    duration_ms=duration_ms, tool_call_id=call_id,
                )
                content = result.content if result.success else (
                    result.content or result.error or "工具执行失败"
                )
                convo.append(ToolMessage(
                    content=str(content), tool_call_id=call_id, name=name,
                ))

    @staticmethod
    def _extract_calls(comp) -> List[dict]:
        calls = getattr(comp, "tool_calls", None)
        if calls:
            out = []
            for i, tc in enumerate(calls):
                if not isinstance(tc, dict):
                    continue
                out.append({
                    "name": str(tc.get("name") or ""),
                    "args": tc.get("args") if isinstance(tc.get("args"), dict) else {},
                    "id": str(tc.get("id") or f"call_{i}"),
                })
            return out
        from autocoder.core.providers import _extract_tool_calls
        return _extract_tool_calls(getattr(comp, "raw", None))

    async def _run_tool(self, name: str, args: dict, ctx, ToolResult, ToolErrorKind):
        import asyncio

        if self.registry is None or not self.registry.has(name):
            return ToolResult.fail(
                f"Error: 未注册的工具 {name}", ToolErrorKind.NOT_FOUND
            )
        if self.policy is not None:
            decision = await self.policy.check(name, args)
            if not decision.allowed:
                return ToolResult.fail(
                    f"Error: 安全策略拦截：{decision.reason}",
                    ToolErrorKind.PERMISSION,
                )
        try:
            return await asyncio.wait_for(
                self.registry.get(name).run(args, ctx), timeout=ctx.timeout_s
            )
        except asyncio.TimeoutError:
            return ToolResult.fail(
                f"Error: 工具执行超时（{ctx.timeout_s}s）", ToolErrorKind.TIMEOUT
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult.fail(
                f"{type(exc).__name__}: {exc}", ToolErrorKind.EXECUTION
            )
