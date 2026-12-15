"""定时 / 后台任务调度器。

支持：
- `@every 30s`：固定间隔
- `*/5 * * * *`：分钟级 cron（每 N 分钟）
- `delay`：一次性延迟任务

实现为进程内 asyncio 调度；跨进程持久化调度属后续增强。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional


def parse_schedule(spec: str) -> float:
    """把调度表达式解析为秒间隔。"""
    spec = spec.strip()
    if spec.startswith("@every") or spec.startswith("@delay"):
        parts = spec.split()
        if len(parts) < 2:
            raise ValueError(f"不支持的调度表达式: {spec}")
        token = parts[1]
        return float(token.rstrip("smh")) * {"s": 1, "m": 60, "h": 3600}[
            token[-1] if token[-1] in "smh" else "s"
        ]
    if spec.startswith("*/") and spec.endswith("* * * *"):
        n = int(spec[2:].split()[0])
        if n <= 0:
            raise ValueError("cron 间隔必须为正")
        return n * 60.0
    raise ValueError(f"不支持的调度表达式: {spec}")


@dataclass
class Job:
    id: str
    name: str
    interval_s: float
    fn: Callable[..., Awaitable[Any]]
    args: tuple = ()
    kwargs: dict = field(default_factory=dict)
    last_run: Optional[float] = None
    last_error: Optional[str] = None
    runs: int = 0
    once: bool = False
    spec: str = ""
    handler: str = ""


class Scheduler:
    def __init__(self, storage_path=None) -> None:
        self._jobs: Dict[str, Job] = {}
        self._running = False
        self._tasks: List[asyncio.Task] = []
        self.storage_path = Path(storage_path) if storage_path else None
        self._handlers: Dict[str, Callable[..., Awaitable[Any]]] = {}
        self._loaded = False

    def register_handler(self, name: str, fn: Callable[..., Awaitable[Any]]) -> None:
        """注册可被持久化配置引用的命名处理函数。"""
        self._handlers[name] = fn

    def every(self, spec: str, fn: Callable[..., Awaitable[Any]], *args,
              name: str = "", handler: str = "", **kwargs) -> str:
        jid = uuid.uuid4().hex[:8]
        job_name = name or getattr(fn, "__name__", "job")
        self._jobs[jid] = Job(
            id=jid, name=job_name, interval_s=parse_schedule(spec), fn=fn,
            args=args, kwargs=kwargs, spec=spec, handler=handler or job_name,
        )
        self._save()
        return jid

    def delay(self, delay_s: float, fn: Callable[..., Awaitable[Any]], *args,
              name: str = "", handler: str = "", **kwargs) -> str:
        jid = uuid.uuid4().hex[:8]
        job_name = name or getattr(fn, "__name__", "job")
        self._jobs[jid] = Job(
            id=jid, name=job_name, interval_s=delay_s, fn=fn, args=args,
            kwargs=kwargs, spec=f"@delay {delay_s}s", handler=handler or job_name,
        )
        self._save()
        return jid

    def list(self) -> List[dict]:
        return [{"id": j.id, "name": j.name, "interval_s": j.interval_s,
                 "runs": j.runs, "last_run": j.last_run,
                 "last_error": j.last_error} for j in self._jobs.values()]

    async def start(self) -> None:
        if self._running:
            return
        if self.storage_path is not None and not self._loaded:
            self.load()
        self._running = True
        self._tasks = [asyncio.create_task(self._loop(job)) for job in self._jobs.values()]

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._tasks.clear()

    async def _loop(self, job: Job) -> None:
        # 一次性延迟任务：到期执行一次即退出
        while self._running:
            await asyncio.sleep(job.interval_s)
            if not self._running:
                break
            try:
                await job.fn(*job.args, **job.kwargs)
                job.last_run = time.time()
                job.runs += 1
            except Exception as exc:  # noqa: BLE001
                job.last_error = f"{type(exc).__name__}: {exc}"
            # 一次性任务：执行一次后退出
            if job.once:
                break

    # 便捷：一次性任务（执行一次后自动结束）
    def once(self, delay_s: float, fn: Callable[..., Awaitable[Any]], *args,
             name: str = "", handler: str = "", **kwargs) -> str:
        jid = uuid.uuid4().hex[:8]
        job_name = name or getattr(fn, "__name__", "job")
        self._jobs[jid] = Job(
            id=jid, name=job_name, interval_s=delay_s, fn=fn, args=args,
            kwargs=kwargs, once=True, spec=f"@delay {delay_s}s",
            handler=handler or job_name,
        )
        self._save()
        return jid

    def remove(self, jid: str) -> bool:
        existed = self._jobs.pop(jid, None) is not None
        if existed:
            self._save()
        return existed

    # ── 持久化 ─────────────────────────────────────────────
    def _save(self) -> None:
        if self.storage_path is None:
            return
        import json

        items = []
        for j in self._jobs.values():
            try:
                kwargs = json.loads(json.dumps(j.kwargs, ensure_ascii=False, default=str))
            except Exception:
                kwargs = {}
            items.append({
                "name": j.name, "spec": j.spec or f"@delay {j.interval_s}s",
                "once": j.once, "handler": j.handler, "kwargs": kwargs,
            })
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            self.storage_path.write_text(
                json.dumps({"jobs": items}, ensure_ascii=False, indent=2), "utf-8"
            )
        except OSError:
            pass

    def load(self) -> int:
        """从持久化文件恢复任务（依赖 register_handler 注册的处理函数）。"""
        import json

        self._loaded = True
        if self.storage_path is None or not self.storage_path.is_file():
            return 0
        try:
            data = json.loads(self.storage_path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        restored = 0
        for item in data.get("jobs") or []:
            fn = self._handlers.get(item.get("handler", ""))
            if fn is None:
                continue
            name = item.get("name", "job")
            handler = item.get("handler", name)
            kwargs = item.get("kwargs") or {}
            if item.get("once"):
                delay = parse_schedule(item.get("spec") or "@delay 0s")
                self.once(delay, fn, name=name, handler=handler, **kwargs)
            else:
                self.every(item.get("spec", ""), fn, name=name,
                            handler=handler, **kwargs)
            restored += 1
        return restored


__all__ = ["Scheduler", "Job", "parse_schedule"]
