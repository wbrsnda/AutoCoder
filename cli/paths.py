"""
路径与环境解析。

历史包袱：仓库源码平铺在根目录，``autocoder/__init__.py`` 把 ``__path__``
指回根目录；且 ``utils/config.py`` 里 ``WORKSPACE_DIR=./workspace`` 是按
**进程 CWD** 解析的，导致「必须在仓库根目录启动」。

统一入口把这两件事收口：
- ``runtime_root()``：源码根（源码检出时是仓库根；wheel 安装时是包目录）
- ``load_environment()``：从多个位置加载 .env，不再依赖 CWD
- ``config_home()`` / ``sessions_dir()``：用户级状态目录（会话、输入历史）
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from dotenv import load_dotenv


def runtime_root() -> Path:
    """
    返回运行时资源根目录（mcp_server / plugins / skills / .env 所在的目录）。

    - 源码检出：``<repo>/cli/paths.py`` → parents[1] = ``<repo>``
    - wheel 安装：``<site-packages>/autocoder/cli/paths.py`` → parents[1] = ``autocoder/``
      （此时 mcp_server/ 等子包同样位于 ``autocoder/`` 下，路径依然成立）
    """
    override = os.getenv("AUTOCODER_HOME")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parents[1]


def config_home() -> Path:
    """用户级配置/状态目录，默认 ``~/.autocoder``。"""
    raw = os.getenv("AUTOCODER_CONFIG_DIR")
    return Path(raw).expanduser().resolve() if raw else (Path.home() / ".autocoder")


def sessions_dir() -> Path:
    return config_home() / "sessions"


def history_file() -> Path:
    return config_home() / "input_history"


def workspace_key(workspace: Path) -> str:
    """会话按工作目录隔离（对齐 Claude Code 的 directory-scoped session）。"""
    return hashlib.sha1(str(workspace.resolve()).encode("utf-8")).hexdigest()[:12]


def resolve_workspace(override: str | None = None) -> Path:
    """
    解析工作区目录：相对路径一律锚定 ``runtime_root()`` 而不是进程 CWD。

    这是「从任意目录、任意终端唤起交互」的关键修复。旧实现
    ``Path("./workspace").resolve()`` 在从别的目录启动时会产生漂移。
    """
    raw = override or os.getenv("WORKSPACE_DIR")
    if raw:
        candidate = Path(raw).expanduser()
        base = candidate if candidate.is_absolute() else (runtime_root() / candidate)
    else:
        base = runtime_root() / "workspace"
    return base.resolve()


def load_environment() -> None:
    """
    按优先级加载 .env（不覆盖已有环境变量，命令行参数随后再覆盖）：
    ``AUTOCODER_HOME`` → 运行时根 → 当前工作目录 → ``~/.autocoder``。
    """
    candidates: list[Path] = []
    override = os.getenv("AUTOCODER_HOME")
    if override:
        candidates.append(Path(override).expanduser() / ".env")
    candidates.extend([
        runtime_root() / ".env",
        Path.cwd() / ".env",
        config_home() / ".env",
    ])

    seen: set[str] = set()
    for path in candidates:
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            load_dotenv(path, override=False)


__all__ = [
    "runtime_root", "config_home", "sessions_dir", "history_file",
    "workspace_key", "resolve_workspace", "load_environment",
]
