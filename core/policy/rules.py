"""默认审批规则：CLI / Web 共用同一套 Policy 配置。"""
from __future__ import annotations

from typing import List, Optional

from autocoder.core.policy.base import (
    ApprovalCallback, Decision, PolicyEngine, PolicyRule,
)

DEFAULT_APPROVAL_RULES: List[PolicyRule] = [
    PolicyRule(
        name="confirm-delete", level=Decision.CONFIRM,
        tool="mcp_delete_file", message="删除文件前需确认",
    ),
    PolicyRule(
        name="confirm-dangerous-bash", level=Decision.CONFIRM,
        tool="mcp_execute_bash",
        conditions=[{
            "field": "command", "operator": "regex_match",
            "pattern": r"rm\s+-rf|mkfs|format\s+[A-Za-z]:|dd\s+if=",
        }],
        message="检测到危险命令，需确认",
    ),
]


def default_policy_engine(
    approval_callback: Optional[ApprovalCallback] = None,
    rules: Optional[List[PolicyRule]] = None,
) -> PolicyEngine:
    """构造带默认审批规则的 PolicyEngine（rules 为 None 时用默认规则）。"""
    return PolicyEngine(
        list(DEFAULT_APPROVAL_RULES if rules is None else rules),
        approval_callback=approval_callback,
    )


__all__ = ["DEFAULT_APPROVAL_RULES", "default_policy_engine"]
