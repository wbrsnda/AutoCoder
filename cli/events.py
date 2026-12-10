"""
CLI 自有的结构化事件协议。

刻意与任何外部运行时解耦：事件是纯数据对象（type / turn_id / payload / ts），
CLI 的 ``stream-json`` 与交互 REPL 只按 ``type`` 字符串消费，所有 import 都落在
``autocoder.cli.*`` 内。这样本分支单独检出即可运行，不依赖其它分支的运行时代码。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

EV_TURN_STARTED = "turn_started"
EV_TURN_COMPLETED = "turn_completed"
EV_TURN_ABORTED = "turn_aborted"
EV_ERROR = "error"
EV_AGENT_MESSAGE = "agent_message"
EV_TOOL_STARTED = "tool_call_started"
EV_TOOL_FINISHED = "tool_call_finished"
EV_PHASE_CHANGED = "phase_changed"
EV_TOKEN_UPDATE = "token_update"
EV_CONTEXT_UPDATE = "context_update"
EV_MEMORY_UPDATE = "memory_update"

TERMINAL_EVENTS = frozenset({EV_TURN_COMPLETED, EV_TURN_ABORTED, EV_ERROR})


@dataclass(frozen=True)
class CliEvent:
    """一条事件。duck-typed 兼容所有按属性读取的消费方。"""

    type: str
    turn_id: str = ""
    payload: dict = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    @classmethod
    def of(cls, etype: str, turn_id: str = "", **payload: Any) -> "CliEvent":
        return cls(type=etype, turn_id=turn_id, payload=payload)


__all__ = [
    "CliEvent", "TERMINAL_EVENTS",
    "EV_TURN_STARTED", "EV_TURN_COMPLETED", "EV_TURN_ABORTED", "EV_ERROR",
    "EV_AGENT_MESSAGE", "EV_TOOL_STARTED", "EV_TOOL_FINISHED",
    "EV_PHASE_CHANGED", "EV_TOKEN_UPDATE", "EV_CONTEXT_UPDATE", "EV_MEMORY_UPDATE",
]
