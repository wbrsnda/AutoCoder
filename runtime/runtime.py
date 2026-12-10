"""AgentRuntime：统一运行门面。

把引擎（`AgentEngine`）、工具注册表、策略、快照、轨迹组合成一个入口，
对 CLI / Web / 评测提供一致的 `run_turn(prompt) -> LoopResult`。
引擎仍负责真正的 Loop 编排；门面负责：
- 事件落盘（TraceStore）
- 把事件流转成结构化 `LoopResult`（含 StepRecord 轨迹）
- 可选 Policy 前置说明（真正的工具级门禁在 Harness 内生效）
"""
from __future__ import annotations

import time
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Optional

from autocoder.core.loop import LoopResult, StepRecord


def event_to_dict(ev: Any) -> dict:
    to_dict = getattr(ev, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    if is_dataclass(ev):
        return asdict(ev)
    return {
        "type": getattr(ev, "type", ""),
        "turn_id": getattr(ev, "turn_id", ""),
        "payload": getattr(ev, "payload", {}) or {},
        "ts": getattr(ev, "ts", time.time()),
    }


class AgentRuntime:
    def __init__(self, engine, registry=None, policy=None, workspace=None,
                 trace=None):
        self.engine = engine
        self.registry = registry
        self.policy = policy
        self.workspace = Path(workspace) if workspace else None
        self.trace = trace

    async def run_turn(self, prompt: str, thread_id: str = "main_session",
                       on_event=None) -> LoopResult:
        t0 = time.time()
        status = "completed"
        message = ""
        error = None
        tool_calls = 0
        trace: list[StepRecord] = []

        try:
            async for ev in self.engine.stream_turn(prompt, thread_id=thread_id):
                d = event_to_dict(ev)
                if on_event is not None:
                    try:
                        on_event(ev)
                    except Exception:
                        pass
                if self.trace is not None:
                    try:
                        self.trace.append(thread_id, d)
                    except Exception:
                        pass

                etype = d.get("type")
                payload = d.get("payload", {}) or {}
                if etype == "agent_message" and payload.get("role") == "architect":
                    message = str(payload.get("content") or "")
                elif etype == "tool_call_finished":
                    tool_calls += 1
                    trace.append(StepRecord(
                        index=tool_calls,
                        phase="act",
                        tool_name=payload.get("tool_name", ""),
                        tool_args=payload.get("args", {}) or {},
                        tool_result=str(payload.get("content", "")),
                        success=bool(payload.get("success", True)),
                        duration_ms=float(payload.get("duration_ms", 0.0) or 0.0),
                    ))
                elif etype == "turn_completed":
                    status = "completed"
                    if not message:
                        message = str(payload.get("summary") or "")
                elif etype == "turn_aborted":
                    status = "interrupted"
                    error = str(payload.get("reason") or "interrupted")
                elif etype == "error":
                    status = "failed"
                    error = str(payload.get("message") or "unknown error")
        except Exception as exc:  # noqa: BLE001
            status = "failed"
            error = f"{type(exc).__name__}: {exc}"

        return LoopResult(
            status=status, message=message, steps=tool_calls + 1,
            tool_calls=tool_calls, duration_ms=int((time.time() - t0) * 1000),
            trace=trace, error=error,
        )
