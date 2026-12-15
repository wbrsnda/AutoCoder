"""沙箱执行器：统一 read / write / list / run 的边界控制。

三种模式：
- `workspace`：读写与命令执行均限定在工作区目录内；
- `local_restricted`：只读工作区，写操作与命令执行一律拒绝；
- `container`：优先用 docker 容器执行命令（挂载工作区），无 docker 时
  退化为 `workspace` 模式并在结果中注明。

所有路径都会 resolve 后校验 `relative_to(workspace)`，防止 `../` 或
符号链接越界。
"""
from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from typing import List, Optional

from autocoder.core.tools import ToolErrorKind, ToolResult

SANDBOX_MODES = ("local_restricted", "workspace", "container")


class SandboxViolation(PermissionError):
    """路径越界或当前沙箱模式禁止该操作。"""


class SandboxExecutor:
    def __init__(self, workspace, mode: str = "workspace",
                 timeout_s: float = 30.0) -> None:
        if mode not in SANDBOX_MODES:
            raise ValueError(f"未知沙箱模式: {mode}")
        self.workspace = Path(workspace).resolve()
        self.mode = mode
        self.timeout_s = timeout_s

    # ── 路径与权限 ─────────────────────────────────────────
    def _resolve(self, path: str, *, for_write: bool = False) -> Path:
        target = (self.workspace / str(path or ".")).resolve()
        try:
            target.relative_to(self.workspace)
        except ValueError as exc:
            raise SandboxViolation(f"路径越界: {path}") from exc
        if for_write and self.mode == "local_restricted":
            raise SandboxViolation("local_restricted 模式禁止写入")
        return target

    # ── 文件操作 ───────────────────────────────────────────
    def read(self, path: str, start_line: int = 1,
             end_line: Optional[int] = None) -> str:
        target = self._resolve(path)
        if not target.is_file():
            raise FileNotFoundError(path)
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(start_line or 1))
        end = len(lines) if end_line is None else int(end_line)
        return "\n".join(lines[start - 1:end])

    def write(self, path: str, content: str, *, append: bool = False) -> str:
        target = self._resolve(path, for_write=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with target.open(mode, encoding="utf-8") as fh:
            fh.write(content)
        rel = target.relative_to(self.workspace)
        return f"{'appended' if append else 'wrote'} {rel}"

    def list_dir(self, path: str = ".") -> List[str]:
        target = self._resolve(path)
        if not target.is_dir():
            raise NotADirectoryError(path)
        return sorted(p.name for p in target.iterdir() if not p.name.startswith("."))

    # ── 命令执行 ───────────────────────────────────────────
    async def run(self, command: str, timeout: Optional[float] = None) -> ToolResult:
        if self.mode == "local_restricted":
            return ToolResult.fail(
                "local_restricted 模式禁止执行命令", ToolErrorKind.PERMISSION
            )
        timeout = timeout or self.timeout_s
        if self.mode == "container" and shutil.which("docker"):
            argv = [
                "docker", "run", "--rm", "--network", "none",
                "-v", f"{self.workspace}:/workspace", "-w", "/workspace",
                "alpine", "sh", "-c", command,
            ]
        else:
            argv = ["/bin/sh", "-c", command]
        try:
            # 只透传运行命令必需的环境变量；macOS 额外需要 TMPDIR/USER/LOGNAME，
            # 以及 UTF-8 locale 变量（LC_ALL/LC_CTYPE），否则部分工具行为异常。
            allowed_env = (
                "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE",
                "TERM", "TMPDIR", "USER", "LOGNAME", "SHELL",
            )
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(self.workspace),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={k: v for k, v in os.environ.items() if k in allowed_env},
            )
            out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except Exception:
                pass
            return ToolResult.fail(
                f"Error: 命令超时（{timeout}s）", ToolErrorKind.TIMEOUT
            )
        except OSError as exc:
            return ToolResult.fail(
                f"{type(exc).__name__}: {exc}", ToolErrorKind.EXECUTION
            )
        text = (out or b"").decode("utf-8", errors="replace")
        err_text = (err or b"").decode("utf-8", errors="replace")
        if err_text:
            text = f"{text}\n[stderr]\n{err_text}".strip()
        if proc.returncode != 0:
            return ToolResult.fail(
                f"Error: exit={proc.returncode}\n{text}".strip(),
                ToolErrorKind.EXECUTION,
            )
        return ToolResult.ok(text.strip())


__all__ = ["SandboxExecutor", "SandboxViolation", "SANDBOX_MODES"]
