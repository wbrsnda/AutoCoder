"""评测 Harness：批量跑任务，统计成功率 / 步数 / 耗时。

`runner_fn` 由调用方注入（可以是真实 Agent、子 Agent 或 Mock），
签名：`async (case: EvalCase) -> dict`，返回需含 status/output/steps/error。
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional


@dataclass
class EvalCase:
    id: str
    task: str
    expect_success: bool = True
    keywords: List[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass
class EvalOutcome:
    case_id: str
    passed: bool
    duration_ms: int
    steps: int = 0
    output: str = ""
    error: Optional[str] = None
    keyword_hits: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id, "passed": self.passed,
            "duration_ms": self.duration_ms, "steps": self.steps,
            "output": self.output[:2000], "error": self.error,
            "keyword_hits": self.keyword_hits,
        }


@dataclass
class EvalReport:
    total: int
    passed: int
    outcomes: List[EvalOutcome] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return self.total - self.passed

    @property
    def success_rate(self) -> float:
        return self.passed / self.total if self.total else 0.0

    def summary(self) -> dict:
        durations = [o.duration_ms for o in self.outcomes]
        steps = [o.steps for o in self.outcomes]
        return {
            "total": self.total, "passed": self.passed, "failed": self.failed,
            "success_rate": round(self.success_rate, 4),
            "avg_duration_ms": round(sum(durations) / len(durations), 2) if durations else 0,
            "avg_steps": round(sum(steps) / len(steps), 2) if steps else 0,
        }


class EvalRunner:
    def __init__(self, runner_fn: Callable[[EvalCase], Any]):
        self.runner_fn = runner_fn

    async def run_case(self, case: EvalCase) -> EvalOutcome:
        t0 = time.time()
        try:
            result = await self.runner_fn(case)
        except Exception as exc:  # noqa: BLE001
            return EvalOutcome(
                case_id=case.id, passed=False,
                duration_ms=int((time.time() - t0) * 1000),
                error=f"{type(exc).__name__}: {exc}",
            )
        duration = int((time.time() - t0) * 1000)
        status = str(result.get("status", ""))
        output = str(result.get("output", ""))
        steps = int(result.get("steps", 0) or 0)
        error = result.get("error")
        hits = [k for k in case.keywords if k.lower() in output.lower()]
        ok = (status in ("completed", "success") and not error
              and all(k.lower() in output.lower() for k in case.keywords))
        if not case.expect_success:
            ok = not ok
        return EvalOutcome(
            case_id=case.id, passed=ok, duration_ms=duration, steps=steps,
            output=output, error=str(error) if error else None, keyword_hits=hits,
        )

    async def run_suite(self, cases: List[EvalCase]) -> EvalReport:
        outcomes: List[EvalOutcome] = []
        for case in cases:
            outcomes.append(await self.run_case(case))
        return EvalReport(total=len(outcomes),
                          passed=sum(1 for o in outcomes if o.passed),
                          outcomes=outcomes)
