"""AutoCoder Web 后端 —— FastAPI + SSE。

架构：**复用统一入口层** `autocoder.cli.app.AutoCoderApp`，
每个 Web 会话对应一个 AutoCoderApp 实例（懒启动），
因此 Web 与 CLI 共享同一套：
  - 会话持久化（--resume / --continue 同一份 SessionStore）
  - 模型 / 沙箱 / 工作区热切换
  - AgentEngine 结构化事件流（runtime.events.AgentEvent）

REST：会话管理 / 发消息 / 中断 / 状态 / 文件 / 记忆
SSE ：实时推送 turn 事件（消息、工具调用、token、阶段）

运行（生产，单端口）：.venv/bin/uvicorn client.server.app:app --port 8000
运行（开发，热更新）：.venv/bin/uvicorn client.server.app:app --reload --port 8000
                         + cd client/web && npm run dev
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from dataclasses import asdict, is_dataclass

from autocoder.cli.app import AutoCoderApp
from autocoder.cli.args import Options
from autocoder.cli.console import Console, detect_capabilities
from autocoder.cli.events import CliEvent
from autocoder.cli.paths import load_environment, resolve_workspace
from autocoder.cli.sessions import SessionStore
from autocoder.store.trace import TraceStore

load_environment()
_SESSION_STORE = SessionStore()


def _default_workspace() -> Path:
    return resolve_workspace(None)


def _default_model() -> str:
    try:
        from autocoder.utils.config import Config
        return Config.ARCHITECT_MODEL
    except Exception:
        return ""


def _workspace_for(ws: "WebSession") -> Path:
    try:
        if ws.app is not None and ws.app.workspace is not None:
            return Path(ws.app.workspace)
    except Exception:
        pass
    return _default_workspace()
from autocoder.core.policy import (
    DEFAULT_APPROVAL_RULES as APPROVAL_RULES, Decision, PolicyEngine, PolicyRule,
)
from autocoder.core.snapshot import SnapshotStore


def _ev_dict(ev) -> dict:
    """把任意事件对象序列化为 dict。

    引擎可能产出 AgentEvent（runtime.events）或 CliEvent（cli.events），
    这里 duck-typing 兼容，避免 Web 层与某一具体事件协议强耦合。
    """
    to_dict = getattr(ev, "to_dict", None)
    if callable(to_dict):
        return to_dict()
    if is_dataclass(ev):
        return asdict(ev)
    return {
        "type": getattr(ev, "type", ""),
        "turn_id": getattr(ev, "turn_id", ""),
        "payload": getattr(ev, "payload", {}) or {},
        "ts": getattr(ev, "ts", time.time()),
    }

ROOT = Path(__file__).resolve().parents[2]  # client/server/app.py -> 仓库根


# ── Web 会话：包一个 AutoCoderApp ─────────────────────────
@dataclass
class WebSession:
    id: str
    title: str
    created_at: float
    app: Optional[AutoCoderApp] = None
    history: list = field(default_factory=list)      # 事件历史（重连回放）
    subscribers: list = field(default_factory=list)  # 每条 SSE 连接一个 Queue
    task: Optional[asyncio.Task] = None
    started: bool = False
    trace_store: Optional[TraceStore] = None
    pending_approvals: dict = field(default_factory=dict)
    policy_engine: Optional[PolicyEngine] = None

    async def ensure_started(self) -> AutoCoderApp:
        if self.started and self.app is not None:
            return self.app
        # mode=headless：让引擎内部 print 静音（verbose=False），事件走 SSE
        opts = Options(mode="headless", session_id=self.id)
        caps = detect_capabilities(no_color=True, ascii_only=True)
        self.policy_engine = PolicyEngine(APPROVAL_RULES,
                                          approval_callback=self._approval_cb)
        app = AutoCoderApp(opts, Console(caps), caps,
                           policy_guard=self.policy_engine,
                           approval_callback=self._approval_cb)
        await app.start()
        self.app = app
        # 同步持久化会话标题（Web 侧改名与 CLI 会话文件保持一致）
        try:
            record = getattr(app, "session_record", None)
            if record is not None:
                if not record.title:
                    record.title = self.title
                    app.session_store.save(app.workspace, record)
                else:
                    self.title = record.title
        except Exception:
            pass
        try:
            self.trace_store = TraceStore(
                Path(app.engine.workspace) / ".autocoder" / "traces"
            )
        except Exception:
            self.trace_store = None
        self.started = True
        return app

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self.subscribers:
            self.subscribers.remove(q)

    def publish(self, event) -> None:
        self.history.append(_ev_dict(event))
        for q in list(self.subscribers):
            q.put_nowait(event)

    async def _approval_cb(self, req) -> bool:
        """CONFIRM 规则的审批回调：发 permission_request 事件并等待前端决定。"""
        import json as _json
        key = f"{req.tool_name}:{_json.dumps(req.args, sort_keys=True, default=str)}"
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending_approvals[key] = fut
        self.publish(CliEvent.of(
            "permission_request", "", key=key, tool_name=req.tool_name,
            args=req.args, reason=req.reason, rule=req.rule,
        ))
        try:
            return bool(await asyncio.wait_for(fut, timeout=120))
        except asyncio.TimeoutError:
            return False
        finally:
            self.pending_approvals.pop(key, None)

    def to_meta(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at,
            "messages": _session_message_count(self),
        }


SESSIONS: dict[str, WebSession] = {}
# 注意：不做全局 turn 锁。每个会话独立引擎，可并发；同会话用 ws.task 防重。
# 历史上这里有一把全局 asyncio.Lock，会把「某个 turn 挂起」放大成所有会话卡死。


def _get(sid: str) -> Optional[WebSession]:
    return SESSIONS.get(sid)


def _session_message_count(ws: WebSession) -> int:
    try:
        if ws.app is not None and getattr(ws.app, "session_record", None) is not None:
            return len(ws.app.session_record.messages)
        record = _SESSION_STORE.get(_workspace_for(ws), ws.id)
        if record is not None:
            return len(record.messages)
    except Exception:
        pass
    return len([h for h in ws.history if h.get("type") == "agent_message"])


_DEFAULT_TITLES = {"", "新会话", "New Session"}


def _derive_title(content: str, limit: int = 30) -> str:
    """从首条用户消息生成会话标题（压缩空白并截断）。"""
    text = " ".join(str(content or "").split()).strip()
    if not text:
        return ""
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _set_session_title(ws: WebSession, title: str) -> None:
    ws.title = title
    try:
        if ws.app is not None and getattr(ws.app, "session_record", None) is not None:
            ws.app.session_record.title = title
            ws.app.session_store.save(ws.app.workspace, ws.app.session_record)
        else:
            _SESSION_STORE.update_title(_workspace_for(ws), ws.id, title)
    except Exception:
        pass


def _maybe_auto_title(ws: WebSession, content: str) -> None:
    """会话仍是默认标题时，用首条用户消息自动命名并通知前端。"""
    if ws.title not in _DEFAULT_TITLES:
        return
    title = _derive_title(content)
    if not title or title in _DEFAULT_TITLES:
        return
    _set_session_title(ws, title)
    try:
        ws.publish(CliEvent.of("session_title", "", session_id=ws.id, title=title))
    except Exception:
        pass


def _new_session(title: str = "新会话", sid: Optional[str] = None) -> WebSession:
    sid = sid or uuid.uuid4().hex[:12]
    now = time.time()
    ws = WebSession(id=sid, title=title, created_at=now)
    SESSIONS[sid] = ws
    try:
        _SESSION_STORE.create(
            _default_workspace(), model=_default_model(), session_id=sid, title=title
        )
    except Exception:
        pass
    return ws


def _load_persisted_sessions() -> int:
    """服务重启后从磁盘恢复会话列表（含完整消息历史）。"""
    try:
        records = _SESSION_STORE.list(_default_workspace())
    except Exception:
        records = []
    count = 0
    for record in records:
        if record.id in SESSIONS:
            continue
        title = record.title or "新会话"
        # 旧会话/自动生成的默认标题：根据首条用户消息回填标题
        if title in _DEFAULT_TITLES:
            first_user = next(
                (m.content for m in record.messages if m.role == "user" and m.content), ""
            )
            derived = _derive_title(first_user)
            if derived and derived not in _DEFAULT_TITLES:
                title = derived
                record.title = title
                try:
                    _SESSION_STORE.save(_default_workspace(), record)
                except Exception:
                    pass
        SESSIONS[record.id] = WebSession(
            id=record.id,
            title=title,
            created_at=record.created_at,
        )
        count += 1
    return count


# ── 状态快照（合并 cli 状态 + 引擎上下文）────────────────
def _build_state(ws: WebSession) -> dict:
    if ws.app is None:
        return {
            "phase": "idle", "status": "idle", "turn_id": "",
            "tool_calls": 0, "max_tool_calls": 15,
            "context": {"files_read": 0, "files_stale": 0, "changed_unread": 0,
                        "dirs_listed": 0, "tool_calls_total": 0},
            "token": {"cum_input": 0, "cum_output": 0, "api_calls": 0, "window": 32768},
            "workspace": "", "sandbox": "", "architect_model": "", "coder_model": "",
            "session_id": ws.id, "title": ws.title,
        }
    try:
        st = ws.app.status()
        tok = ws.app.usage()
        ctx = ws.app.engine.get_state().get("context", {})
        return {
            **st,
            "token": tok,
            "context": ctx,
            "session_id": ws.id,
            "title": ws.title,
        }
    except Exception:
        return {"session_id": ws.id, "title": ws.title}


# ── 生命周期 ─────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 优先恢复磁盘上的历史会话；没有历史时才预创建默认会话
    _load_persisted_sessions()
    if not SESSIONS:
        _new_session("新会话")
    yield
    # 刻意不调用 app.stop()：MCP stdio_client 的 anyio cancel scope 与进入它的
    # 任务绑定，跨任务 aclose 会抛异常并污染进程内状态。引擎采用「懒启动 + 常驻」，
    # 随进程退出由 uvicorn / OS 统一回收 MCP 子进程。
    # 这也是多会话稳定可用的前提（已验证：多引擎共存不 stop 时全部正常）。


app = FastAPI(title="AutoCoder", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)


async def _run_turn(ws: WebSession, content: str) -> None:
    try:
        app = await ws.ensure_started()

        def on_event(ev) -> None:
            ws.publish(ev)
            if ws.trace_store is not None:
                try:
                    from autocoder.runtime.runtime import event_to_dict
                    ws.trace_store.append(ws.id, event_to_dict(ev))
                except Exception:
                    pass

        result = await app.run_turn(content, on_event=on_event)
        print(f"[turn] {ws.id} status={result.status} error={result.error!r}", flush=True)
    except Exception as e:
        import traceback
        traceback.print_exc()
        ws.publish(CliEvent.of("error", "", message=f"运行时异常: {e}"))
    finally:
        try:
            ws.publish(CliEvent.of("status_update", "", snapshot=_build_state(ws)))
        except Exception:
            pass


# ── REST ─────────────────────────────────────────────────
@app.get("/api/health")
async def health():
    return {"ok": True, "sessions": len(SESSIONS)}


@app.get("/api/state")
async def state(sid: Optional[str] = None):
    if sid:
        ws = _get(sid)
        return _build_state(ws) if ws else JSONResponse({"error": "会话不存在"}, status_code=404)
    # 默认返回最近会话的状态
    if not SESSIONS:
        return {}
    latest = sorted(SESSIONS.values(), key=lambda s: s.created_at, reverse=True)[0]
    return _build_state(latest)


@app.get("/api/sessions")
async def list_sessions():
    return [ws.to_meta() for ws in
            sorted(SESSIONS.values(), key=lambda s: s.created_at, reverse=True)]


@app.post("/api/sessions")
async def create_session(payload: dict = None):
    title = (payload or {}).get("title") or "新会话"
    ws = _new_session(title)
    return ws.to_meta()


@app.get("/api/sessions/{sid}/messages")
async def session_messages(sid: str):
    """返回该会话持久化的全部对话消息（用户 / 助手 / 工具 / 系统）。"""
    ws = _get(sid)
    if ws is None:
        return JSONResponse({"error": "会话不存在"}, status_code=404)
    messages: list = []
    try:
        if ws.app is not None and getattr(ws.app, "session_record", None) is not None:
            messages = ws.app.session_messages()
        else:
            record = _SESSION_STORE.get(_workspace_for(ws), sid)
            if record is not None:
                messages = [m.to_dict() for m in record.messages]
    except Exception:
        messages = []
    return {"session_id": sid, "messages": messages}


@app.delete("/api/sessions/{sid}")
async def delete_session(sid: str):
    ws = _get(sid)
    if ws is None:
        return JSONResponse({"error": "会话不存在"}, status_code=404)
    if ws.task and not ws.task.done():
        if ws.app:
            await ws.app.abort()
    # 刻意不调用 ws.app.stop()：跨任务关闭 MCP stdio_client 的 anyio cancel scope
    # 会抛 "Attempted to exit cancel scope in a different task" 并污染进程内
    # anyio/asyncio 状态，使后续启动的引擎 LLM 调用永久挂起（见 lifespan 注释）。
    try:
        _SESSION_STORE.delete(_workspace_for(ws), sid)
    except Exception:
        pass
    del SESSIONS[sid]
    return {"ok": True}


@app.post("/api/sessions/{sid}/messages")
async def send_message(sid: str, payload: dict):
    ws = _get(sid)
    if ws is None:
        return JSONResponse({"error": "会话不存在"}, status_code=404)
    content = (payload or {}).get("content", "").strip()
    if not content:
        return JSONResponse({"error": "消息为空"}, status_code=400)
    if ws.task and not ws.task.done():
        return JSONResponse({"error": "当前 turn 进行中，请等待或中断"}, status_code=409)

    _maybe_auto_title(ws, content)
    ws.task = asyncio.create_task(_run_turn(ws, content))
    return {"ok": True, "title": ws.title}


@app.post("/api/sessions/{sid}/confirm")
async def confirm(sid: str, payload: dict):
    ws = _get(sid)
    if ws is None:
        return JSONResponse({"error": "会话不存在"}, status_code=404)
    payload = payload or {}
    key = payload.get("key", "")
    fut = ws.pending_approvals.get(key)
    if fut is not None and not fut.done():
        fut.set_result(bool(payload.get("allow")))
    return {"ok": True}


@app.post("/api/sessions/{sid}/interrupt")
async def interrupt(sid: str):
    ws = _get(sid)
    if ws and ws.app:
        await ws.app.abort()
    return {"ok": True}


@app.post("/api/sessions/{sid}/title")
async def rename_session(sid: str, payload: dict):
    ws = _get(sid)
    if ws:
        title = str((payload or {}).get("content") or "").strip()
        if title:
            _set_session_title(ws, title)
            try:
                ws.publish(CliEvent.of("session_title", "", session_id=ws.id, title=title))
            except Exception:
                pass
    return {"ok": True, "title": ws.title if ws else ""}


@app.post("/api/sessions/{sid}/model")
async def set_model(sid: str, payload: dict):
    ws = _get(sid)
    if not ws or not ws.app:
        return JSONResponse({"error": "会话未启动"}, status_code=409)
    ok, msg = await ws.app.set_model(
        model=payload.get("model"),
        architect=payload.get("architect_model"),
        coder=payload.get("coder_model"),
    )
    return {"ok": ok, "message": msg}


@app.post("/api/sessions/{sid}/sandbox")
async def set_sandbox(sid: str, payload: dict):
    ws = _get(sid)
    if not ws or not ws.app:
        return JSONResponse({"error": "会话未启动"}, status_code=409)
    ok, msg = await ws.app.set_sandbox(payload.get("mode", "workspace_write"))
    return {"ok": ok, "message": msg}


@app.post("/api/sessions/{sid}/workspace")
async def set_workspace(sid: str, payload: dict):
    ws = _get(sid)
    if not ws or not ws.app:
        return JSONResponse({"error": "会话未启动"}, status_code=409)
    ok, msg = await ws.app.set_workspace(payload.get("path", ""))
    return {"ok": ok, "message": msg}


# ── SSE ──────────────────────────────────────────────────
@app.get("/api/sessions/{sid}/events")
async def event_stream(sid: str, request: Request, replay: bool = True):
    ws = _get(sid)
    if ws is None:
        return JSONResponse({"error": "会话不存在"}, status_code=404)

    q = ws.subscribe()

    async def gen():
        if replay:
            for h in ws.history:
                yield f"event: {h['type']}\ndata: {json.dumps(h, ensure_ascii=False, default=str)}\n\n"
        yield f"event: ready\ndata: {'{\"ok\":true}'}\n\n"
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    d = _ev_dict(ev)
                    yield f"event: {d['type']}\ndata: {json.dumps(d, ensure_ascii=False, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            ws.unsubscribe(q)

    return StreamingResponse(
        gen(), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ── 工作区文件 ───────────────────────────────────────────
def _safe_workspace_path(ws: WebSession, rel: str) -> Optional[Path]:
    if ws.app is None:
        return None
    base = ws.app.workspace
    try:
        target = (base / rel).resolve()
        target.relative_to(base.resolve())
        return target
    except (ValueError, OSError):
        return None


@app.get("/api/files")
async def list_files(sid: str, path: str = "."):
    ws = _get(sid)
    target = _safe_workspace_path(ws, path) if ws else None
    if target is None:
        return {"error": "会话未启动或路径越界"}
    if not target.exists():
        return {"error": "不存在"}
    if target.is_file():
        return {"file": path, "content": target.read_text(encoding="utf-8", errors="replace")}
    items = []
    for p in sorted(target.iterdir()):
        if p.name.startswith("."):
            continue
        try:
            items.append({"name": p.name, "dir": p.is_dir(),
                          "size": p.stat().st_size if p.is_file() else 0})
        except OSError:
            continue
    return {"path": path, "items": items}


@app.get("/api/file")
async def read_file(sid: str, path: str):
    ws = _get(sid)
    target = _safe_workspace_path(ws, path) if ws else None
    if target is None or not target.is_file():
        return JSONResponse({"error": "文件不存在或越界"}, status_code=404)
    return {"path": path, "content": target.read_text(encoding="utf-8", errors="replace")}


# ── 记忆 ─────────────────────────────────────────────────
@app.get("/api/memories")
async def memories(sid: str, path: str = ""):
    ws = _get(sid)
    if ws is None or ws.app is None:
        return {"items": []}
    base = ws.app.engine.workspace / ".autocoder" / "memories"
    try:
        target = (base / path).resolve()
        target.relative_to(base.resolve())
    except (ValueError, OSError):
        return {"error": "路径越界"}
    if not target.exists():
        return {"items": []}
    if target.is_file():
        return {"file": path, "content": target.read_text(encoding="utf-8", errors="replace")}
    items = []
    for p in sorted(target.iterdir()):
        if p.name in (".git", ".gitkeep"):
            continue
        items.append({"name": p.name, "dir": p.is_dir()})
    return {"path": path, "items": items}


@app.get("/api/sessions/{sid}/trace")
async def session_trace(sid: str):
    ws = _get(sid)
    if ws is None or ws.trace_store is None:
        return {"session_id": sid, "events": [], "stats": {"events": 0, "by_type": {}}}
    return {
        "session_id": sid,
        "events": ws.trace_store.read(sid),
        "stats": ws.trace_store.stats(sid),
    }


@app.get("/api/sessions/{sid}/trace/replay")
async def session_trace_replay(sid: str, up_to_seq: Optional[int] = None):
    ws = _get(sid)
    if ws is None or ws.trace_store is None:
        return {"session_id": sid, "events": []}
    events = ws.trace_store.read(sid)
    if up_to_seq is not None:
        events = [e for e in events if e.get("seq", 0) <= up_to_seq]
    return {"session_id": sid, "events": events, "stats": ws.trace_store.stats(sid)}


@app.get("/api/sessions/{sid}/trace/export")
async def session_trace_export(sid: str):
    ws = _get(sid)
    if ws is None or ws.trace_store is None:
        return JSONResponse({"error": "会话未启动或暂无轨迹"}, status_code=404)
    text = ws.trace_store.export(sid)
    return JSONResponse({
        "session_id": sid,
        "format": "json",
        "content": text,
    })


@app.post("/api/sessions/{sid}/trace/fork")
async def session_trace_fork(sid: str, payload: dict = None):
    ws = _get(sid)
    if ws is None or ws.trace_store is None:
        return JSONResponse({"error": "会话未启动或暂无轨迹"}, status_code=404)
    payload = payload or {}
    new_id = str(payload.get("new_session_id") or f"{sid}-fork-{uuid.uuid4().hex[:6]}")
    up_to = payload.get("up_to_seq")
    try:
        copied = ws.trace_store.fork(sid, new_id, up_to_seq=up_to)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "session_id": new_id, "copied": copied}


def _snapshot_store(ws: WebSession) -> Optional[SnapshotStore]:
    if ws is None:
        return None
    workspace = None
    if ws.app is not None:
        try:
            workspace = ws.app.engine.workspace
        except Exception:
            workspace = None
    if workspace is None:
        try:
            from autocoder.cli.paths import resolve_workspace
            workspace = resolve_workspace(None)
        except Exception:
            return None
    try:
        return SnapshotStore(workspace)
    except Exception:
        return None


@app.get("/api/sessions/{sid}/snapshots")
async def list_snapshots(sid: str):
    store = _snapshot_store(_get(sid))
    if store is None:
        return {"items": []}
    return {"items": store.list()}


@app.post("/api/sessions/{sid}/snapshot")
async def create_snapshot(sid: str, payload: dict):
    store = _snapshot_store(_get(sid))
    if store is None:
        return JSONResponse({"error": "会话未启动"}, status_code=409)
    payload = payload or {}
    paths = payload.get("paths") or []
    if not paths:
        return JSONResponse({"error": "paths 为空"}, status_code=400)
    sid_snap = store.snapshot(paths, label=payload.get("label", ""))
    return {"ok": True, "snapshot": sid_snap}


@app.post("/api/sessions/{sid}/rollback")
async def rollback(sid: str, payload: dict):
    store = _snapshot_store(_get(sid))
    if store is None:
        return JSONResponse({"error": "会话未启动"}, status_code=409)
    snap_id = (payload or {}).get("snapshot_id", "")
    try:
        restored = store.rollback(snap_id)
    except KeyError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    return {"ok": True, "restored": restored}


@app.get("/api/memory_summary")
async def memory_summary(sid: Optional[str] = None):
    ws = _get(sid) if sid else None
    if ws is None or ws.app is None:
        return {"summary": ""}
    return {"summary": ws.app.memory_summary()}


# ── 生产静态托管（可选）──────────────────────────────────
WEB_DIST = ROOT / "client" / "web" / "dist"
if WEB_DIST.exists():
    assets = WEB_DIST / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/")
    def index():
        return FileResponse(str(WEB_DIST / "index.html"))
