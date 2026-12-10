"""Policy / Approval 门禁。

规则声明式（tool + conditions），决策三态：
- ALLOW：直接放行
- DENY：拒绝并给出原因
- CONFIRM：需要用户确认；若未提供 approval_callback 则视为拒绝（fail-closed）

与既有 `orchestrator/hook_engine.py` 的关系：Hook 负责正则/日志式拦截，
Policy 负责带审批语义的门禁；二者可叠加，Policy 在 Harness 执行前生效。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Optional


class Decision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    CONFIRM = "confirm"


@dataclass
class PolicyDecision:
    decision: Decision
    reason: str = ""
    rule: str = ""

    @property
    def allowed(self) -> bool:
        return self.decision == Decision.ALLOW

    @classmethod
    def allow(cls) -> "PolicyDecision":
        return cls(Decision.ALLOW)

    @classmethod
    def deny(cls, reason: str, rule: str = "") -> "PolicyDecision":
        return cls(Decision.DENY, reason=reason, rule=rule)

    @classmethod
    def confirm(cls, reason: str = "", rule: str = "") -> "PolicyDecision":
        return cls(Decision.CONFIRM, reason=reason, rule=rule)


@dataclass
class PolicyRule:
    name: str
    level: Decision
    tool: Optional[str] = None          # None = 所有工具
    conditions: List[dict] = field(default_factory=list)
    message: str = ""

    def matches(self, tool_name: str, args: Dict[str, Any]) -> bool:
        if self.tool and self.tool != tool_name:
            return False
        if not self.conditions:
            # 无条件 DENY 危险；无条件 CONFIRM/ALLOW 视为匹配
            return self.level != Decision.DENY
        for cond in self.conditions:
            if not self._check(cond, tool_name, args):
                return False
        return True

    @staticmethod
    def _check(cond: dict, tool_name: str, args: Dict[str, Any]) -> bool:
        field_name = cond.get("field", "")
        op = cond.get("operator", "contains")
        pattern = cond.get("pattern", "")
        if field_name == "tool_name":
            value = tool_name
        else:
            value = args.get(field_name, "")
            if not isinstance(value, str):
                value = str(value)
        if op == "regex_match":
            try:
                return bool(re.search(pattern, value, re.IGNORECASE))
            except re.error:
                return False
        if op == "contains":
            return pattern in value
        if op == "equals":
            return pattern == value
        if op == "starts_with":
            return value.startswith(pattern)
        return False


@dataclass
class ApprovalRequest:
    tool_name: str
    args: Dict[str, Any]
    rule: str
    reason: str = ""


ApprovalCallback = Callable[[ApprovalRequest], Awaitable[bool]]


class PolicyEngine:
    def __init__(self, rules: Optional[List[PolicyRule]] = None,
                 approval_callback: Optional[ApprovalCallback] = None):
        self.rules: List[PolicyRule] = list(rules or [])
        self.approval_callback = approval_callback

    def load_rules(self, rules: List[PolicyRule]) -> None:
        self.rules = list(rules)

    def add_rule(self, rule: PolicyRule) -> None:
        self.rules.append(rule)

    async def check(self, tool_name: str, args: Dict[str, Any]) -> PolicyDecision:
        # DENY 优先，其次 CONFIRM，最后 ALLOW（首条命中即返回，按注册顺序）
        for rule in self.rules:
            if not rule.matches(tool_name, args):
                continue
            if rule.level == Decision.DENY:
                return PolicyDecision.deny(rule.message or f"规则 {rule.name} 禁止", rule.name)
            if rule.level == Decision.CONFIRM:
                if self.approval_callback is None:
                    return PolicyDecision.deny(
                        f"操作需确认（规则 {rule.name}），但当前无审批通道", rule.name
                    )
                ok = await self.approval_callback(ApprovalRequest(
                    tool_name=tool_name, args=args, rule=rule.name,
                    reason=rule.message,
                ))
                if ok:
                    return PolicyDecision.allow()
                return PolicyDecision.deny(f"用户拒绝（规则 {rule.name}）", rule.name)
            return PolicyDecision.allow()
        return PolicyDecision.allow()
