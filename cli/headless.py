"""
非交互（headless）运行器。

对齐业界约定：
- Codex CLI：进度写 stderr，最终结果写 stdout，保证管道拿到干净结果
- Claude Code：``--output-format json`` 单个 result 对象；``stream-json`` 为 JSONL 事件流
- Gemini CLI：明确的退出码（0 成功 / 1 运行错误 / 42 输入错误 / 130 中断）

事件流消费 ``cli.events.CliEvent``（纯数据：type / turn_id / payload），
由 CLI 自包含引擎产出，本分支单独检出即可运行。
``_map_event`` 是唯一的映射点，按 type 字符串分发，不绑定具体事件类。
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from autocoder.cli import __version__
from autocoder.cli.app import AutoCoderApp, TurnResult
from autocoder.cli.args import (
    EXIT_ERROR, EXIT_INTERRUPTED, EXIT_LIMIT, EXIT_OK, Options,
)
from autocoder.cli.console import Console


def _json_line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str) + "\n"


def _map_event(event: Any) -> dict:
    """把通用 AgentEvent 映射为 CLI 的 JSONL 事件（贴近 Codex / Claude 的形态）。"""
    etype = getattr(event, "type", "")
    payload = getattr(event, "payload", {}) or {}
    turn_id = getattr(event, "turn_id", "")

    if etype == "turn_started":
        return {"type": "turn.started", "turn_id": turn_id,
                "user_input": payload.get("user_input", "")}
    if etype == "agent_message":
        return {"type": "message", "turn_id": turn_id,
                "role": payload.get("role", "assistant"),
                "content": payload.get("content", "")}
    if etype == "tool_call_started":
        return {"type": "item.started", "turn_id": turn_id,
                "item": {"type": "tool_call", "name": payload.get("tool_name", ""),
                         "args": payload.get("args", {})}}
    if etype == "tool_call_finished":
        return {"type": "item.completed", "turn_id": turn_id,
                "item": {"type": "tool_call", "name": payload.get("tool_name", ""),
                         "success": payload.get("success", True),
                         "blocked": payload.get("blocked", False),
                         "content": str(payload.get("content", ""))[:2000]}}
    if etype == "phase_changed":
        return {"type": "phase", "turn_id": turn_id, "phase": payload.get("phase", "")}
    if etype == "token_update":
        return {"type": "usage", "turn_id": turn_id,
                "snapshot": payload.get("snapshot", {})}
    if etype == "context_update":
        return {"type": "context", "turn_id": turn_id,
                "stats": payload.get("stats", {})}
    if etype == "memory_update":
        return {"type": "memory", "turn_id": turn_id,
                "message": payload.get("message", "")}
    if etype == "turn_completed":
        return {"type": "turn.completed", "turn_id": turn_id,
                "summary": payload.get("summary", "")}
    if etype == "turn_aborted":
        return {"type": "turn.aborted", "turn_id": turn_id,
                "reason": payload.get("reason", "")}
    if etype == "error":
        return {"type": "error", "turn_id": turn_id,
                "message": payload.get("message", "")}
    return {"type": etype or "event", "turn_id": turn_id, "payload": payload}


def _exit_code(result: TurnResult) -> int:
    if result.status == "interrupted":
        return EXIT_INTERRUPTED
    if result.limit_exceeded:
        return EXIT_LIMIT
    if not result.ok:
        return EXIT_ERROR
    return EXIT_OK


def _write_last_message(path_value: str | None, message: str, console: Console) -> None:
    if not path_value:
        return
    try:
        path = Path(path_value).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(message, encoding="utf-8")
    except OSError as exc:
        console.warn(f"写入 --output-last-message 失败: {exc}")


async def _run_stream_json(app: AutoCoderApp, console: Console, options: Options) -> int:
    status = app.status()
    console.emit_raw(_json_line({
        "type": "init",
        "version": __version__,
        "session_id": status["session_id"],
        "thread_id": status["thread_id"],
        "model": {"architect": status["architect_model"], "coder": status["coder_model"]},
        "workspace": status["workspace"],
        "terminal": console.caps.platform,
        "num_prompts": len(options.prompts),
        "ts": time.time(),
    }))

    started = time.time()
    last: TurnResult | None = None
    total_tool_calls = 0

    for index, prompt in enumerate(options.prompts):
        console.emit_raw(_json_line({
            "type": "prompt", "index": index, "text": prompt[:4000],
        }))

        def on_event(event: Any) -> None:
            console.emit_raw(_json_line(_map_event(event)))

        result = await app.run_turn(prompt, on_event=on_event)
        last = result
        total_tool_calls += len(result.tool_calls)
        console.emit_raw(_json_line({
            "type": "result",
            "subtype": "success" if result.ok else "error",
            "is_error": not result.ok,
            "index": index,
            "turn_id": result.turn_id,
            "status": result.status,
            "result": result.message,
            "duration_ms": result.duration_ms,
            "tool_calls": len(result.tool_calls),
            "usage": result.usage,
            "error": result.error,
        }))
        if not result.ok:
            break

    final = last or TurnResult(prompt="")
    console.emit_raw(_json_line({
        "type": "final",
        "subtype": "success" if final.ok else "error",
        "is_error": not final.ok,
        "result": final.message,
        "session_id": app.status()["session_id"],
        "num_turns": len(options.prompts),
        "total_tool_calls": total_tool_calls,
        "duration_ms": int((time.time() - started) * 1000),
        "usage": final.usage,
    }))
    _write_last_message(options.output_last_message, final.message, console)
    return _exit_code(final)


async def _run_batch(app: AutoCoderApp, console: Console, options: Options) -> int:
    started = time.time()
    last: TurnResult | None = None
    total_tool_calls = 0
    errors: list[str] = []

    for prompt in options.prompts:
        result = await app.run_turn(prompt)
        last = result
        total_tool_calls += len(result.tool_calls)
        if not result.ok:
            errors.append(result.error or result.status)
            break

    final = last or TurnResult(prompt="")
    duration_ms = int((time.time() - started) * 1000)
    status = app.status()

    if options.output_format == "json":
        console.emit_raw(_json_line({
            "type": "result",
            "subtype": "success" if final.ok else "error",
            "is_error": not final.ok,
            "result": final.message,
            "session_id": status["session_id"],
            "num_turns": len(options.prompts),
            "total_tool_calls": total_tool_calls,
            "duration_ms": duration_ms,
            "usage": final.usage,
            "errors": errors,
            "version": __version__,
        }))
    else:
        if final.message:
            console.emit_result(final.message)
        if options.verbose:
            console.dim(
                f"[{final.status}] turn={final.turn_id} "
                f"tools={total_tool_calls} duration={duration_ms}ms",
                stream="stderr",
            )
        if errors:
            console.error("; ".join(errors))

    _write_last_message(options.output_last_message, final.message, console)
    return _exit_code(final)


async def run_headless(app: AutoCoderApp, console: Console, options: Options) -> int:
    # 引擎的 print() 全部改道 stderr，stdout 只保留结构化结果
    with console.progress_to_stderr():
        if options.output_format == "stream-json":
            return await _run_stream_json(app, console, options)
        return await _run_batch(app, console, options)


__all__ = ["run_headless"]
