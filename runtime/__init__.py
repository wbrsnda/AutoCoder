"""通用 Agent 运行时（入口通用能力）。

把「装配 / 流式事件 / 会话管理 / 中断」从具体 UI 中抽离，
使 CLI、Web、未来桌面端都能复用同一套核心能力。

注意：这里只导出轻量的 events（不导入 events 以外的重模块），
避免 state_machine -> runtime.events 的导入触发重的 engine 循环。
"""
from autocoder.runtime.events import AgentEvent, EventType

__all__ = ["AgentEvent", "EventType"]
