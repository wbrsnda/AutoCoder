"""预算控制：步数 / token / 成本。

与 LoopPolicy 配合，在每一步开始前检查是否超额。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class Budget:
    max_steps: Optional[int] = None
    max_input_tokens: Optional[int] = None
    max_output_tokens: Optional[int] = None
    max_total_tokens: Optional[int] = None
    max_cost_usd: Optional[float] = None

    def exhausted(
        self,
        *,
        steps: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cost_usd: float = 0.0,
    ) -> Optional[str]:
        """返回超额原因；未超额返回 None。"""
        if self.max_steps is not None and steps >= self.max_steps:
            return f"步数预算耗尽（{steps}/{self.max_steps}）"
        if self.max_input_tokens is not None and input_tokens >= self.max_input_tokens:
            return f"输入 token 预算耗尽（{input_tokens}/{self.max_input_tokens}）"
        if self.max_output_tokens is not None and output_tokens >= self.max_output_tokens:
            return f"输出 token 预算耗尽（{output_tokens}/{self.max_output_tokens}）"
        total = input_tokens + output_tokens
        if self.max_total_tokens is not None and total >= self.max_total_tokens:
            return f"总 token 预算耗尽（{total}/{self.max_total_tokens}）"
        if self.max_cost_usd is not None and cost_usd >= self.max_cost_usd:
            return f"成本预算耗尽（${cost_usd:.4f}/${self.max_cost_usd:.4f}）"
        return None
