"""内核层：可插拔接口与实现。

只定义契约（Protocol/ABC）与轻量实现，具体实现可替换：
- tools：统一工具协议 + 注册表
- providers：LLM 适配器 + 多模型路由 / Failover
- budget：步数 / token / 成本预算
- loop：Observe→Plan→Act→Verify→Reflect 状态与策略
"""
from autocoder.core.tools import (
    Tool, ToolResult, ToolSpec, ToolContext, ToolErrorKind, ToolRegistry,
)
from autocoder.core.adapters import (
    LangChainToolAdapter, build_registry, providers_from_config,
)
from autocoder.core.providers import (
    Completion, LLMProvider, FailoverProvider, LangChainProvider,
)
from autocoder.core.budget import Budget
from autocoder.core.loop import (
    AgentLoop, LoopPhase, LoopState, LoopPolicy, LoopResult, StepRecord,
)
from autocoder.core.sandbox import SandboxExecutor, SandboxViolation

__all__ = [
    "Tool", "ToolResult", "ToolSpec", "ToolContext", "ToolErrorKind", "ToolRegistry",
    "LangChainToolAdapter", "build_registry", "providers_from_config",
    "Completion", "LLMProvider", "FailoverProvider", "LangChainProvider",
    "Budget",
    "AgentLoop", "LoopPhase", "LoopState", "LoopPolicy", "LoopResult", "StepRecord",
    "SandboxExecutor", "SandboxViolation",
]
