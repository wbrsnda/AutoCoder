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
from typing import Any, Awaitable, Callable, Dict, List, Optional


def parse_schedule(spec: str) -> float:
    """把调度表达式解析为秒间隔。"""
    spec = spec.strip()
    if spec.startswith("@every"):
        token = spec.split()[1]
        return float(token.rstrip("smh") ) * {"s": 1, "m": 60, "h": 3600}[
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


class Scheduler:
    def __init__(self) -> None:
        self._jobs: Dict[str, Job] = {}
        self._running = False
        self._tasks: List[asyncio.Task] = []

    def every(self, spec: str, fn: Callable[..., Awaitable[Any]], *args,
              name: str = "", **kwargs) -> str:
        jid = uuid.uuid4().hex[:8]
        self._jobs[jid] = Job(
            id=jid, name=name or getattr(fn, "__name__", "job"),
            interval_s=parse_schedule(spec), fn=fn, args=args, kwargs=kwargs,
        )
        return jid

    def delay(self, delay_s: float, fn: Callable[..., Awaitable[Any]], *args,
              name: str = "", **kwargs) -> str:
        jid = uuid.uuid4().hex[:8]
        self._jobs[jid] = Job(
            id=jid, name=name or getattr(fn, "__name__", "job"),
            interval_s=delay_s, fn=fn, args=args, kwargs=kwargs,
        )
        return jid

    def list(self) -> List[dict]:
        return [{"id": j.id, "name": j.name, "interval_s": j.interval_s,
                 "runs": j.runs, "last_run": j.last_run,
                 "last_error": j.last_error} for j in self._jobs.values()]

    async def start(self) -> None:
        if self._running:
            return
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
             name: str = "", **kwargs) -> str:
        jid = uuid.uuid4().hex[:8]
        self._jobs[jid] = Job(
            id=jid, name=name or getattr(fn, "__name__", "job"),
            interval_s=delay_s, fn=fn, args=args, kwargs=kwargs, once=True,
        )
        return jid


__all__ = ["Scheduler", "Job", "parse_schedule"]
