"""
Turn 生命周期模型。

这个模块在历史重构中丢失了：初版是 `state/turn_state.py`（只含 TurnPhase），
在 commit c834bd2 被删除后没有迁移到 `models/turn.py`，
但 main.py / state_machine.py / tasks/* 一直按 `autocoder.models.turn` 导入，
导致当前代码无法启动。这里按所有调用点反推补齐接口。

注意：main.py 顶部的 ALLOWED_MSGPACK_MODULES 注册了 TurnStatus / TurnPhase，
用于 LangGraph MemorySaver 的 msgpack 序列化白名单，因此这两个类型必须
保持为本模块顶层的 str Enum。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class TurnStatus(str, Enum):
    """一次 Turn 的状态。"""
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    ABORTED = "aborted"
    INTERRUPTED = "interrupted"


class TurnPhase(str, Enum):
    """Turn 内部阶段，用于遥测与路由可读性。"""
    IDLE = "idle"
    ARCHITECTURE = "architecture"
    DELEGATION = "delegation"
    EXECUTION = "execution"
    REVIEW = "review"
    CONFIRMING = "confirming"
    COMPLETED = "completed"


@dataclass
class TokenUsage:
    """单次 Turn 的 token 用量累计。"""
    api_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    compactions: int = 0

    def add_api_call(self, input_tokens: int, output_tokens: int, total_tokens: int) -> None:
        self.api_calls += 1
        self.input_tokens += int(input_tokens or 0)
        self.output_tokens += int(output_tokens or 0)
        self.total_tokens += int(total_tokens or 0)

    def to_dict(self) -> Dict[str, int]:
        return {
            "api_calls": self.api_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.total_tokens,
            "compactions": self.compactions,
        }


@dataclass
class TurnContext:
    """
    一次 Turn 的运行时上下文。

    存在两套实例，各自职责不同：
    - main.py / TaskScheduler 持有：管生命周期、status、最终回复
    - build_graph 闭包内持有：管 tool_calls 预算、phase、token_usage
    两者通过 turn_id 关联（_ensure_fresh_turn_ctx 会同步 id）。
    """
    max_tool_calls: int = 15
    turn_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: TurnStatus = TurnStatus.PENDING
    phase: TurnPhase = TurnPhase.IDLE
    tool_calls: int = 0
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    last_agent_message: Optional[str] = None
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    aborted_reason: Optional[str] = None

    @property
    def duration_ms(self) -> Optional[int]:
        if self.started_at is None:
            return None
        end = self.completed_at if self.completed_at is not None else time.time()
        return int((end - self.started_at) * 1000)

    def increment_tool_call(self) -> bool:
        """记录一次工具调用，返回是否已耗尽预算。"""
        self.tool_calls += 1
        return self.tool_calls >= self.max_tool_calls

    def complete(self, message: Optional[str] = None) -> None:
        if message is not None:
            self.last_agent_message = message
        self.status = TurnStatus.COMPLETED
        self.phase = TurnPhase.COMPLETED
        self.completed_at = time.time()

    def interrupt(self, reason: Any = None) -> None:
        self.aborted_reason = str(reason) if reason is not None else None
        lowered = self.aborted_reason.lower() if self.aborted_reason else ""
        self.status = (
            TurnStatus.INTERRUPTED
            if "interrupt" in lowered
            else TurnStatus.ABORTED
        )
        self.completed_at = time.time()

    def to_event(self) -> Dict[str, Any]:
        return {
            "turn_id": self.turn_id,
            "status": self.status.value,
            "phase": self.phase.value,
            "tool_calls": self.tool_calls,
            "max_tool_calls": self.max_tool_calls,
            "duration_ms": self.duration_ms,
            "token_usage": self.token_usage.to_dict(),
        }


__all__ = ["TurnContext", "TurnStatus", "TurnPhase", "TokenUsage"]
