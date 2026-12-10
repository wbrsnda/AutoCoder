"""
AutoCoder 包入口。

仓库里所有源码都平铺在根目录（agent/、harness/、context/ ...），
但代码统一使用 `autocoder.*` 前缀导入，README 也要求以
`python -m autocoder.main` 启动。这个包不复制源码，而是把
`__path__` 指回仓库根目录，让 `autocoder.agent.state_machine`
解析到 `<root>/agent/state_machine.py`。

这样既不改动历史文件布局，又能在大小写敏感的文件系统上运行。
"""
from __future__ import annotations

import os as _os
import sys as _sys

_ROOT = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

if _ROOT not in _sys.path:
    _sys.path.insert(0, _ROOT)

# 让本包的子模块从仓库根目录查找（平铺布局）
__path__ = [_ROOT]

__all__ = []
