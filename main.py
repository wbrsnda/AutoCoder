"""
兼容入口（Compatibility Shim）。

历史上 ``python -m autocoder.main`` 是唯一启动方式，入口逻辑（参数、REPL、
输出）全部硬编码在这里。统一入口层落地后，所有能力迁移到 ``autocoder.cli``，
本文件只保留薄薄一层转发，保证既有命令 / 脚本不失效：

    python -m autocoder.main              # 等价于 autocoder（交互）
    python -m autocoder.main -p "..."    # 等价于 -p（headless）

推荐直接使用 ``autocoder`` / ``python -m autocoder.cli``。
"""
from __future__ import annotations

import os

# LangGraph MemorySaver 的 msgpack 白名单必须在 langgraph 导入前设置。
os.environ["ALLOWED_MSGPACK_MODULES"] = (
    "autocoder.models.turn:TurnStatus,"
    "autocoder.models.turn:TurnPhase"
)

from autocoder.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
