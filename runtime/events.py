"""结构化事件协议 —— SSE 流式传输的基础。

设计目标：
- UI 无关：任何客户端（Web / CLI / 桌面）都能消费同一份事件。
- 自描述：每个事件带 type + turn_id + payload，前端按 type 渲染。
- 可序列化：to_sse() 直接产出 SSE 文本帧。

事件分四类：
1. 生命周期：turn_started / turn_completed / turn_aborted / error
2. 进度：phase_changed / agent_message / stream_delta
3. 工具：tool_call_started / tool_call_finished / permission_request
4. 观测：token_update / context_update / memory_update / status
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional


class EventType(str, Enum):
    # 生命周期
    TURN_STARTED = "turn_started"
    TURN_COMPLETED = "turn_completed"
    TURN_ABORTED = "turn_aborted"
    ERROR = "error"
    # 进度
    PHASE_CHANGED = "phase_changed"
    AGENT_MESSAGE = "agent_message"
    STREAM_DELTA = "stream_delta"
    # 工具
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_FINISHED = "tool_call_finished"
    PERMISSION_REQUEST = "permission_request"
    PERMISSION_RESOLVED = "permission_resolved"
    # 观测
    TOKEN_UPDATE = "token_update"
    CONTEXT_UPDATE = "context_update"
    MEMORY_UPDATE = "memory_update"
    STATUS = "status"
    STATUS_UPDATE = "status_update"


@dataclass
class AgentEvent:
    type: str
    turn_id: str = ""
    payload: Dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "type": self.type,
            "turn_id": self.turn_id,
            "payload": self.payload,
            "ts": self.ts,
        }

    def to_sse(self) -> str:
        """产出标准 SSE 帧：event: <type>\\ndata: <json>\\n\\n"""
        data = json.dumps(self.to_dict(), ensure_ascii=False, default=str)
        return f"event: {self.type}\ndata: {data}\n\n"

    # ── 便捷构造 ──────────────────────────────────────────
    @classmethod
    def turn_started(cls, turn_id: str, user_input: str = "") -> "AgentEvent":
        return cls(EventType.TURN_STARTED.value, turn_id, {"user_input": user_input})

    @classmethod
    def turn_completed(cls, turn_id: str, summary: str = "", **kw) -> "AgentEvent":
        return cls(EventType.TURN_COMPLETED.value, turn_id, {"summary": summary, **kw})

    @classmethod
    def turn_aborted(cls, turn_id: str, reason: str = "") -> "AgentEvent":
        return cls(EventType.TURN_ABORTED.value, turn_id, {"reason": reason})

    @classmethod
    def error(cls, turn_id: str, message: str, **kw) -> "AgentEvent":
        return cls(EventType.ERROR.value, turn_id, {"message": message, **kw})

    @classmethod
    def phase(cls, turn_id: str, phase: str, **kw) -> "AgentEvent":
        return cls(EventType.PHASE_CHANGED.value, turn_id, {"phase": phase, **kw})

    @classmethod
    def agent_message(cls, turn_id: str, role: str, content: str, **kw) -> "AgentEvent":
        return cls(EventType.AGENT_MESSAGE.value, turn_id,
                   {"role": role, "content": content, **kw})

    @classmethod
    def tool_started(cls, turn_id: str, tool_name: str, args: dict,
                     tool_call_id: str = "", index: int = 0) -> "AgentEvent":
        return cls(EventType.TOOL_CALL_STARTED.value, turn_id,
                   {"tool_name": tool_name, "args": args,
                    "tool_call_id": tool_call_id, "index": index})

    @classmethod
    def tool_finished(cls, turn_id: str, tool_name: str, args: dict, content: str,
                      success: bool, duration_ms: float = 0.0,
                      tool_call_id: str = "", index: int = 0,
                      blocked: bool = False, error: str = "") -> "AgentEvent":
        return cls(EventType.TOOL_CALL_FINISHED.value, turn_id,
                   {"tool_name": tool_name, "args": args, "content": content,
                    "success": success, "duration_ms": duration_ms,
                    "tool_call_id": tool_call_id, "index": index,
                    "blocked": blocked, "error": error})

    @classmethod
    def token_update(cls, turn_id: str, snapshot: dict) -> "AgentEvent":
        return cls(EventType.TOKEN_UPDATE.value, turn_id, {"snapshot": snapshot})

    @classmethod
    def context_update(cls, turn_id: str, stats: dict) -> "AgentEvent":
        return cls(EventType.CONTEXT_UPDATE.value, turn_id, {"stats": stats})

    @classmethod
    def memory_update(cls, turn_id: str, message: str, **kw) -> "AgentEvent":
        return cls(EventType.MEMORY_UPDATE.value, turn_id, {"message": message, **kw})

    @classmethod
    def status_update(cls, turn_id: str, snapshot: dict) -> "AgentEvent":
        return cls(EventType.STATUS_UPDATE.value, turn_id, {"snapshot": snapshot})
