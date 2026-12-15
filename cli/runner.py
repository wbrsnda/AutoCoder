"""
入口编排：解析意图 → 探测终端 → 选择运行模式 → 返回退出码。

这里刻意保持「薄」：不装配引擎、不解析 Agent 事件，只负责把
CLI（参数 + 终端）与自包含引擎（CliAgentEngine）接起来。
"""
from __future__ import annotations

import asyncio
import sys
import traceback
from typing import Optional

from autocoder.cli import __version__
from autocoder.cli.args import (
    CliUsageError, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_OK, EXIT_USAGE,
    Options, resolve,
)
from autocoder.cli.console import (
    Console, TerminalCapabilities, configure_stdio, detect_capabilities,
)
from autocoder.cli.paths import load_environment, resolve_workspace
from autocoder.cli.sessions import SessionStore


def _configure_windows_event_loop() -> None:
    """Windows 上显式使用 Proactor（支持 asyncio 子进程，MCP stdio 需要）。"""
    if sys.platform != "win32":
        return
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except (AttributeError, NotImplementedError):
        pass


async def _drive(opts: Options, console: Console, caps: TerminalCapabilities) -> int:
    from autocoder.cli.app import AutoCoderApp, make_cli_approval_callback
    from autocoder.cli.headless import run_headless
    from autocoder.cli.input import InputReader
    from autocoder.cli.session import InteractiveSession
    from autocoder.core.policy import default_policy_engine

    approval_cb = make_cli_approval_callback(console, opts)
    policy = default_policy_engine(approval_callback=approval_cb)

    if opts.is_headless:
        # 引擎启动期的 print()（Hook / Sandbox / Memory 等）也必须走 stderr，
        # 否则 stdout 的结构化结果（text/json/stream-json）会被进度日志污染。
        with console.progress_to_stderr():
            async with AutoCoderApp(opts, console, caps, policy_guard=policy,
                                    approval_callback=approval_cb) as app:
                return await run_headless(app, console, opts)

    # 交互模式：启动期输出同样经过终端能力降级（传统 cmd 控制台不输出 emoji/ANSI）
    with console.sanitize_stdout():
        async with AutoCoderApp(opts, console, caps, policy_guard=policy,
                                approval_callback=approval_cb) as app:
            reader = InputReader(console, caps, opts)
            return await InteractiveSession(app, console, reader, opts).run()


def _print_version(console: Console) -> int:
    console.emit_result(f"AutoCoder {__version__}  (Python {sys.version.split()[0]}, {sys.platform})")
    return EXIT_OK


def _print_sessions(opts: Options, console: Console) -> int:
    workspace = resolve_workspace(opts.workspace)
    store = SessionStore(enabled=True)
    records = store.list(workspace)
    console.emit_result(f"工作区 {workspace} 的会话（共 {len(records)} 个）：")
    for record in records[:30]:
        console.emit_result(
            f"  {record.id}  turns={len(record.turns)}  "
            f"model={record.model}  updated={int(record.updated_at)}"
        )
    if not records:
        console.emit_result("  （暂无，运行一次交互或 -p 任务后会创建）")
    return EXIT_OK


async def _run_eval(opts: Options, console: Console, caps: TerminalCapabilities) -> int:
    import json

    from autocoder.cli.app import AutoCoderApp, make_cli_approval_callback
    from autocoder.core.policy import default_policy_engine
    from autocoder.store.eval import EvalRunner, load_cases, make_app_runner

    try:
        cases = load_cases(opts.eval_file)
    except Exception as exc:  # noqa: BLE001
        console.error(f"加载评测用例失败: {exc}")
        return EXIT_USAGE
    if not cases:
        console.error("评测用例为空或格式不正确")
        return EXIT_USAGE

    approval_cb = make_cli_approval_callback(console, opts)
    policy = default_policy_engine(approval_callback=approval_cb)
    with console.progress_to_stderr():
        async with AutoCoderApp(opts, console, caps, policy_guard=policy,
                                approval_callback=approval_cb) as app:
            report = await EvalRunner(make_app_runner(app)).run_suite(cases)
    console.emit_raw(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n")
    return EXIT_OK if report.failed == 0 else EXIT_ERROR


def _print_doctor(opts: Options, console: Console, caps: TerminalCapabilities) -> int:
    from autocoder.cli.app import AutoCoderApp

    app = AutoCoderApp(opts, console, caps)
    app._apply_overrides()  # 仅解析配置，不启动引擎/MCP Server
    console.banner("AutoCoder · Doctor", "环境与终端能力自检（不会连接 LLM）")
    failed = 0
    for label, ok, detail in app.doctor_report():
        mark = console.style("[OK]", "green") if ok else console.style("[!!]", "yellow")
        console.line(f"  {mark} {label}: {detail}")
        if not ok and not label.startswith("可选依赖"):
            failed += 1
    console.rule()
    if failed:
        console.warn(f"{failed} 项检查未通过（可选依赖缺失不影响运行）")
    else:
        console.success("✅ 关键检查全部通过")
    return EXIT_OK


def run(argv: Optional[list[str]] = None) -> int:
    # 1) 先修正 stdio 编码，再加载环境，最后才解析参数
    configure_stdio()
    load_environment()

    try:
        preliminary = detect_capabilities()
        opts = resolve(argv, preliminary)
    except SystemExit as exc:
        # argparse --help / 参数错误
        return int(exc.code or 0)
    except CliUsageError as exc:
        sys.stderr.write(f"autocoder: {exc}\n")
        return EXIT_USAGE

    caps = detect_capabilities(
        force_color=opts.force_color,
        no_color=opts.no_color,
        ascii_only=opts.ascii_only,
    )
    console = Console(caps)

    try:
        if opts.mode == "version":
            return _print_version(console)
        if opts.mode == "list_sessions":
            return _print_sessions(opts, console)
        if opts.mode == "doctor":
            return _print_doctor(opts, console, caps)
        if opts.mode == "eval":
            return asyncio.run(_run_eval(opts, console, caps))

        _configure_windows_event_loop()
        return asyncio.run(_drive(opts, console, caps))
    except KeyboardInterrupt:
        console.warn("已中断")
        return EXIT_INTERRUPTED
    except CliUsageError as exc:
        console.error(f"{exc}")
        return EXIT_USAGE
    except Exception as exc:
        console.error(f"{type(exc).__name__}: {exc}")
        if opts.verbose:
            traceback.print_exc()
        return EXIT_ERROR


__all__ = ["run"]
