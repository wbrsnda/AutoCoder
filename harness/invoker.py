"""
Tool Invoker - 统一执行闭环引擎。
流程：
schema校验 → 权限检查 → 已读复用 → turn内去重 → PreHook →
执行(超时/重试) → PostHook → 自愈 → 观测 → 审计
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from autocoder.harness.schema import ToolSchema, infer_schema_from_langchain_tool
from autocoder.harness.permissions import (
    PermissionPolicy, PermissionLevel, DEFAULT_TOOL_PERMISSIONS
)
from autocoder.harness.telemetry import TelemetryCollector, ToolSpan, SpanStatus
from autocoder.harness.self_heal import SelfHealAnalyzer, HealSuggestion
from autocoder.harness.audit import AuditLogger


@dataclass
class InvocationResult:
    tool_name: str
    args: Dict[str, Any]
    content: str
    success: bool
    span: ToolSpan
    heal: Optional[HealSuggestion] = None
    blocked: bool = False

    @property
    def error(self) -> Optional[str]:
        return self.span.error

    def to_tool_message_content(self) -> str:
        if self.heal and not self.success:
            return self.content + "\n\n" + self.heal.to_llm_prompt()
        return self.content


class ToolInvoker:
    def __init__(
        self,
        tool_map: Dict[str, Any],
        permission_policy: PermissionPolicy,
        hook_engine=None,
        file_tracker=None,
        audit_logger: Optional[AuditLogger] = None,
        default_timeout: float = 90.0,
        max_retries: int = 1,
        read_summarizer: Optional[Callable[[str, str], str]] = None,
        policy_guard=None,
        approval_callback=None,
        snapshot_store=None,
    ):
        self.tool_map = tool_map
        self.policy = permission_policy
        # 可选：声明式 Policy 门禁（ALLOW/DENY/CONFIRM）。
        # CONFIRM 时由 PolicyEngine 内部 await approval_callback 得到用户决定。
        self.policy_guard = policy_guard
        self.approval_callback = approval_callback
        self.snapshot_store = snapshot_store
        self.hook_engine = hook_engine
        self.file_tracker = file_tracker
        self.audit = audit_logger
        self.default_timeout = default_timeout
        self.max_retries = max_retries
        self.read_summarizer = read_summarizer
        self.healer = SelfHealAnalyzer()

        self._schemas: Dict[str, ToolSchema] = {}
        for name, obj in tool_map.items():
            try:
                self._schemas[name] = infer_schema_from_langchain_tool(obj)
            except Exception:
                self._schemas[name] = ToolSchema(name=name, description="", params=[])

    @staticmethod
    def _snapshot_targets(tool_name: str, args: Dict[str, Any]) -> List[str]:
        """返回写类工具会改动的工作区相对路径（供自动快照）。"""
        paths: List[str] = []
        if tool_name == "mcp_write_files":
            for item in args.get("files") or []:
                if isinstance(item, dict) and item.get("file_path"):
                    paths.append(str(item["file_path"]))
        elif tool_name == "mcp_move_files":
            for src in args.get("sources") or []:
                if src:
                    paths.append(str(src))
        elif tool_name in (
            "mcp_write_file", "mcp_append_file", "mcp_apply_patch",
            "mcp_delete_file", "mcp_move_file",
        ):
            for key in ("file_path", "source"):
                val = args.get(key)
                if isinstance(val, str) and val:
                    paths.append(val)
        return paths

    async def invoke(
        self,
        tool_name: str,
        args: Dict[str, Any],
        telemetry: TelemetryCollector,
    ) -> InvocationResult:
        perm = DEFAULT_TOOL_PERMISSIONS.get(tool_name, PermissionLevel.READ)
        span = telemetry.start_span(tool_name, args, permission_level=perm.name)

        if tool_name not in self.tool_map:
            return self._fail(span, args, f"Error: Tool not registered: {tool_name}", blocked=True)

        # Schema 校验
        schema = self._schemas.get(tool_name)
        if schema:
            ok, err, normalized = schema.validate(args)
            if not ok:
                return self._fail(span, args, f"Error: Schema validation failed: {err}", blocked=True)
            args = normalized

        span.metadata["normalized_args"] = args

        # 权限检查
        allowed, deny_reason = self.policy.check(tool_name, perm)
        if not allowed:
            return self._fail(span, args, f"Error: {deny_reason}", blocked=True)

        # Policy 门禁（在 Hook 之前；CONFIRM 会等待用户决定）
        if self.policy_guard is not None:
            decision = await self.policy_guard.check(tool_name, args)
            if not decision.allowed:
                return self._fail(
                    span, args,
                    f"Error: 安全策略拦截：{decision.reason}",
                    blocked=True,
                )

        # 已读文件复用摘要
        if tool_name == "mcp_read_file" and self.file_tracker:
            fp = args.get("file_path", "")
            snap = self.file_tracker._files.get(fp)
            if snap and snap.was_read and not snap.is_stale:
                summary = self.file_tracker.get_file_summary(fp)
                msg = f"[Already read] {fp}. Summary: {summary}. Re-read only if the file changed."
                span.finish(SpanStatus.OK, result=msg)
                self._log(span)
                return InvocationResult(
                    tool_name=tool_name,
                    args=args,
                    content=msg,
                    success=True,
                    span=span,
                )

        # ★ 只做 turn 内去重，不再跨 turn 去重
        # 但 mcp_read_file 如果文件已被修改 → 允许重新读
        if self._is_duplicate_in_current_turn(telemetry, tool_name, args):
            if tool_name == "mcp_read_file" and self.file_tracker:
                fp = args.get("file_path", "")
                snap = self.file_tracker._files.get(fp)
                if snap and snap.is_stale:
                    pass  # 文件已修改，允许重新读
                else:
                    msg = f"Error: [Duplicate call skipped in current turn] {tool_name}"
                    span.finish(SpanStatus.BLOCKED, result=msg, error=msg)
                    self._log(span)
                    return InvocationResult(
                        tool_name=tool_name, args=args, content=msg,
                        success=False, span=span, blocked=True,
                        heal=self.healer.analyze(tool_name, args, msg),
                    )
            else:
                msg = f"Error: [Duplicate call skipped in current turn] {tool_name}"
                span.finish(SpanStatus.BLOCKED, result=msg, error=msg)
                self._log(span)
                return InvocationResult(
                    tool_name=tool_name, args=args, content=msg,
                    success=False, span=span, blocked=True,
                    heal=self.healer.analyze(tool_name, args, msg),
                )

        # PreToolUse Hook
        if self.hook_engine:
            from autocoder.orchestrator.hook_engine import HookEvent
            hook_ctx = {"tool_name": tool_name, **args}
            hook_res = self.hook_engine.evaluate(HookEvent.PRE_TOOL_USE, tool_name, hook_ctx)
            if hook_res.should_block:
                return self._fail(
                    span,
                    args,
                    f"Error: Blocked by hook: {hook_res.block_reason}",
                    blocked=True,
                )

        # 自动快照：写操作执行前对目标文件打快照（Phase 2 安全回滚）
        snapshot_targets = self._snapshot_targets(tool_name, args)
        if snapshot_targets and self.snapshot_store is not None:
            try:
                snap_id = self.snapshot_store.snapshot(
                    snapshot_targets, label=f"auto:{tool_name}"
                )
                span.metadata["snapshot_id"] = snap_id
            except Exception:
                pass

        last_err = ""
        final_status = SpanStatus.ERROR

        for attempt in range(self.max_retries + 1):
            span.retry_count = attempt
            try:
                tool_obj = self.tool_map[tool_name]
                if hasattr(tool_obj, "ainvoke"):
                    coro = tool_obj.ainvoke(args)
                else:
                    coro = asyncio.to_thread(tool_obj.invoke, args)

                result = await asyncio.wait_for(coro, timeout=self.default_timeout)
                result_str = str(result)

                if result_str.startswith("Error"):
                    last_err = result_str
                    if not self._is_retryable(result_str) or attempt >= self.max_retries:
                        break
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue

                # ★ Python import 验证：写入 .py 文件后自动检查 import 路径
                verify_note = self._verify_python_imports(tool_name, args, result_str)
                if verify_note:
                    result_str = f"{result_str}\n\n[IMPORT CHECK] {verify_note}"

                span.finish(
                    SpanStatus.OK if attempt == 0 else SpanStatus.RETRIED,
                    result=result_str,
                )
                self._post_hook(tool_name, args, result_str, success=True)
                self._log(span)
                return InvocationResult(
                    tool_name=tool_name,
                    args=args,
                    content=result_str,
                    success=True,
                    span=span,
                )

            except asyncio.CancelledError:
                span.finish(SpanStatus.ERROR, error="Cancelled")
                self._log(span)
                raise
            except asyncio.TimeoutError:
                last_err = f"Error: Timeout after {self.default_timeout}s"
                final_status = SpanStatus.TIMEOUT
                break
            except Exception as e:
                last_err = f"Error: {type(e).__name__}: {e}"
                if attempt < self.max_retries:
                    await asyncio.sleep(0.2 * (attempt + 1))
                    continue
                break

        heal = self.healer.analyze(tool_name, args, last_err)
        span.finish(final_status, result=last_err, error=last_err)
        self._post_hook(tool_name, args, last_err, success=False)
        self._log(span)

        return InvocationResult(
            tool_name=tool_name,
            args=args,
            content=last_err,
            success=False,
            span=span,
            heal=heal,
        )

    async def invoke_many(
        self,
        calls: List[tuple],
        telemetry: TelemetryCollector,
    ) -> List[InvocationResult]:
        return await asyncio.gather(*[
            self.invoke(name, args, telemetry)
            for name, args in calls
        ])

    def _is_duplicate_in_current_turn(
        self,
        telemetry: TelemetryCollector,
        tool_name: str,
        args: Dict[str, Any],
    ) -> bool:
        """
        只检查当前 turn 的 telemetry spans。
        注意：当前 span 已经加入 telemetry.spans，所以要排除最后一个。
        """
        for s in telemetry.spans[:-1]:
            if s.tool_name != tool_name:
                continue
            prev_args = s.metadata.get("normalized_args")
            if prev_args == args:
                return True
        return False

    def _fail(
        self,
        span: ToolSpan,
        args: dict,
        msg: str,
        blocked: bool = False,
    ) -> InvocationResult:
        span.finish(
            SpanStatus.BLOCKED if blocked else SpanStatus.ERROR,
            result=msg,
            error=msg,
        )
        self._log(span)
        heal = self.healer.analyze(span.tool_name, args, msg)
        return InvocationResult(
            tool_name=span.tool_name,
            args=args,
            content=msg,
            success=False,
            span=span,
            heal=heal,
            blocked=blocked,
        )

    def _log(self, span: ToolSpan) -> None:
        if self.audit:
            self.audit.write(span)

    def _post_hook(
        self,
        tool_name: str,
        args: dict,
        result: str,
        success: bool,
    ) -> None:
        if self.hook_engine:
            from autocoder.orchestrator.hook_engine import HookEvent
            self.hook_engine.evaluate(
                HookEvent.POST_TOOL_USE,
                tool_name,
                {
                    "tool_name": tool_name,
                    **args,
                    "result": result[:300],
                    "success": success,
                },
            )

        if not self.file_tracker or not tool_name.startswith("mcp_"):
            return

        self.file_tracker.record_tool_call(
            tool_name,
            args,
            result_preview=result[:200],
            success=success,
            content=result[:4000],
        )

        if not success:
            return

        fp = args.get("file_path", "")

        if tool_name == "mcp_read_file" and fp:
            if self.read_summarizer:
                summary = self.read_summarizer(fp, result)
            else:
                summary = f"{len(result.splitlines())} lines"
            self.file_tracker.record_file_read(fp, result, summary[:500])

        elif tool_name == "mcp_list_dir":
            self.file_tracker.record_dir_listing(args.get("directory", "."), result)

        elif tool_name == "mcp_write_file" and fp:
            self.file_tracker.record_file_modified(fp)

        elif tool_name == "mcp_append_file" and fp:
            self.file_tracker.record_file_appended(fp)

        elif tool_name == "mcp_apply_patch" and fp:
            self.file_tracker.record_file_modified(fp)

        elif tool_name == "mcp_delete_file" and fp:
            self.file_tracker.record_file_deleted(fp)

        elif tool_name == "mcp_write_files" and success:
            for entry in args.get("files", []):
                fpath = entry.get("file_path", "")
                if fpath:
                    self.file_tracker.record_file_modified(fpath)

        elif tool_name == "mcp_move_file" and success:
            src = args.get("source", "")
            dst = args.get("destination", "")
            if src:
                self.file_tracker.record_file_deleted(src)
            if dst:
                self.file_tracker.record_file_modified(dst)

        elif tool_name == "mcp_move_files" and success:
            for src in args.get("sources", []):
                if src:
                    self.file_tracker.record_file_deleted(src)
            dst_dir = args.get("destination_dir", "")
            if dst_dir:
                self.file_tracker.record_file_modified(dst_dir)

        elif tool_name == "mcp_create_directory":
            pass  # 目录创建不影响文件跟踪状态

    @staticmethod
    def _is_retryable(error: str) -> bool:
        low = error.lower()
        non_retry = [
            "not found",
            "permission",
            "blocked",
            "invalid",
            "duplicate",
            "missing",
            "must be",
            "read-only",
            "appears",
            "access denied",
        ]
        return not any(k in low for k in non_retry)

    def _verify_python_imports(
        self,
        tool_name: str,
        args: dict,
        tool_result: str,
    ) -> str:
        """
        写入 .py 文件后做轻量 import 验证。
        不阻塞执行，只返回诊断提示追加到工具输出中。

        检查项：
        1. ast.parse 语法检查
        2. from-import 路径与目录名的连字符/下划线不匹配
        """
        if tool_name not in ("mcp_write_file", "mcp_write_files"):
            return ""

        # 收集所有被写入的 .py 文件
        py_files = []
        if tool_name == "mcp_write_file":
            fp = args.get("file_path", "")
            if fp.endswith(".py"):
                py_files.append(fp)
        else:  # mcp_write_files
            for entry in args.get("files", []):
                fp = entry.get("file_path", "")
                if fp.endswith(".py"):
                    py_files.append(entry)

        if not py_files:
            return ""

        import ast as _ast
        import os as _os

        workspace = _os.environ.get("AUTOCODER_WORKSPACE", ".")
        notes = []

        for entry in py_files:
            if isinstance(entry, dict):
                fp = entry.get("file_path", "")
                content = entry.get("content", "")
            else:
                fp = entry
                content = ""

            if not fp:
                continue

            # 1. 语法检查
            if content:
                try:
                    _ast.parse(content)
                except SyntaxError as e:
                    notes.append(f"{fp}: SyntaxError: {e}")

            # 2. import 路径 vs 目录名检查
            #    读取实际文件内容（可能比 args 中的 content 更新）
            full_path = _os.path.join(workspace, fp)
            try:
                with open(full_path, encoding="utf-8") as f:
                    file_content = f.read()
            except Exception:
                file_content = content

            if file_content:
                try:
                    tree = _ast.parse(file_content)
                except SyntaxError:
                    continue  # already reported above

                for node in _ast.walk(tree):
                    if isinstance(node, _ast.ImportFrom) and node.module:
                        mod = node.module
                        parts = mod.split(".")
                        root = parts[0]  # e.g., "knowbase_agent"

                        # 检测1：import 路径本身含连字符 → 百分百炸
                        if "-" in root:
                            notes.append(
                                f"{fp}: import '{mod}' uses hyphens — "
                                f"Python cannot import hyphens. Rename to "
                                f"'{root.replace('-', '_')}'"
                            )
                            break

                        # 检测2：目录名用连字符但 import 用下划线 → 路径不匹配
                        #    例如: import knowbase_agent → 但目录是 knowbase-agent/
                        alt_root = root.replace("_", "-")
                        if alt_root != root and _os.path.isdir(
                            _os.path.join(workspace, alt_root)
                        ):
                            notes.append(
                                f"{fp}: import '{mod}' uses underscore but "
                                f"directory '{alt_root}/' exists — rename "
                                f"directory to '{root}/' or change import to "
                                f"'{alt_root}.{'.'.join(parts[1:])}'"
                            )
                            break

                        # 检测3：目录名用下划线但 import 用连字符
                        alt_root2 = root.replace("-", "_")
                        if alt_root2 != root and _os.path.isdir(
                            _os.path.join(workspace, alt_root2)
                        ):
                            notes.append(
                                f"{fp}: import '{mod}' uses hyphen but "
                                f"directory '{alt_root2}/' exists — change import to "
                                f"'{alt_root2}.{'.'.join(parts[1:])}'"
                            )
                            break

        if notes:
            return "⚠️  " + " | ".join(notes[:3])  # 最多 3 条
        return ""