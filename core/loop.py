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
