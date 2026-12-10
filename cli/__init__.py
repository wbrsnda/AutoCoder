"""
AutoCoder 统一入口层（Universal CLI Entry）。

设计目标
--------
把「怎么启动、怎么和用户交互、输出给谁看」从「Agent 引擎怎么跑」里拆出来，
使同一套引擎可以挂到任意终端/调用方上：

- 交互 REPL：macOS/Linux TTY、Windows Terminal、传统 cmd.exe、PowerShell、IDE 内置终端
- 非交互（headless）：``-p`` 一次性任务、stdin 管道、脚本 / CI / Git Hook
- 结构化输出：``text`` / ``json`` / ``stream-json``（JSONL 事件流）
- 会话：``--continue`` / ``--resume`` / ``--session-id``
- 交互内命令：``/help`` ``/status`` ``/model`` ``/compact`` 等 slash commands

参考了 Claude Code、OpenAI Codex CLI、Gemini CLI 的入口约定：
``-p``、``--output-format``、``--resume``、stdin 管道、进度走 stderr / 结果走 stdout。

本模块保持极轻量，只在真正需要时才导入重量级依赖（langgraph / mcp 等），
保证 ``autocoder --version`` / ``--help`` 在没有配置 LLM 的环境里也能秒回。

装配是**自包含**的：``cli/engine.py`` + ``cli/events.py`` + ``cli/mcp_tools.py``
只依赖仓库已提交模块，不引用任何其它会话 / 分支的运行时代码，
因此本分支单独检出即可运行。
"""
from __future__ import annotations

import os

# LangGraph MemorySaver 用 msgpack 序列化状态时，会校验自定义类型白名单。
# 必须在任何 langgraph 模块被导入之前设置（历史上由 main.py 顶部完成）。
os.environ["ALLOWED_MSGPACK_MODULES"] = (
    "autocoder.models.turn:TurnStatus,"
    "autocoder.models.turn:TurnPhase"
)

__version__ = "7.1.0"

__all__ = ["__version__", "main"]


def main(argv: list[str] | None = None) -> int:
    """控制台脚本 / ``python -m autocoder`` 的统一入口，返回进程退出码。"""
    # 延迟导入：--version / --help 不需要拉起整个 Agent 栈
    from autocoder.cli.runner import run
    return run(argv)
