import React, { useCallback, useEffect, useRef, useState } from 'react'
import { api, connectEvents } from './api'
import MessageStream from './MessageStream'
import StatusPanel from './StatusPanel'

let seq = 0
const nid = () => ++seq

// 把后端持久化的消息记录转换为前端渲染节点（历史回放）
function nodesFromMessages(messages) {
  const out = []
  for (const m of messages || []) {
    if (m.role === 'user') {
      out.push({ kind: 'divider', key: `d-${nid()}`, text: '新任务' })
      out.push({ kind: 'msg', key: `m-${nid()}`, role: 'user', content: m.content || '', ts: m.ts })
    } else if (m.role === 'tool') {
      const status = m.success ? 'ok' : (m.blocked ? 'blocked' : 'error')
      out.push({
        kind: 'tool', key: `t-${nid()}`, name: m.name || 'tool',
        args: m.args || {}, status, content: m.content || '',
        duration: m.duration_ms || 0, error: m.error || '', ts: m.ts,
      })
    } else {
      out.push({
        kind: 'msg', key: `m-${nid()}`, role: m.role || 'system',
        content: m.content || '', ts: m.ts,
      })
    }
  }
  return out
}

const PHASES = [
  { key: 'architecture', label: '规划' },
  { key: 'delegation', label: '委派' },
  { key: 'execution', label: '执行' },
  { key: 'review', label: '审查' },
]

export default function App() {
  const [sessions, setSessions] = useState([])
  const [sid, setSid] = useState(null)
  const [nodes, setNodes] = useState([])
  const [snapshot, setSnapshot] = useState(null)
  const [phase, setPhase] = useState('idle')
  const [running, setRunning] = useState(false)
  const [input, setInput] = useState('')
  const [error, setError] = useState('')
  const [permission, setPermission] = useState(null)
  const [ready, setReady] = useState(false)
  const [editingId, setEditingId] = useState(null)
  const [editTitle, setEditTitle] = useState('')
  const closeRef = useRef(null)
  const inputRef = useRef(null)
  const cancelEditRef = useRef(false)

  // ── 事件处理 ──────────────────────────────────────
  const handleEvent = useCallback((type, data) => {
    const p = data.payload || {}
    switch (type) {
      case 'ready':
        setReady(true)
        break
      case 'turn_started':
        setRunning(true)
        setPhase('architecture')
        setNodes((prev) => {
          const added = [{ kind: 'divider', key: `d-${nid()}`, text: '新任务' }]
          if (p.user_input) {
            added.push({
              kind: 'msg', key: `m-${nid()}`, role: 'user',
              content: p.user_input, ts: data.ts,
            })
          }
          return [...prev, ...added]
        })
        break
      case 'phase_changed':
        setPhase(p.phase || 'idle')
        break
      case 'agent_message':
        setNodes((prev) => [...prev, {
          kind: 'msg', key: nid(), role: p.role || 'system',
          content: p.content || '', ts: data.ts,
        }])
        break
      case 'tool_call_started': {
        const hasIndex = p.index != null
        const key = hasIndex ? `tool-${data.turn_id}-${p.index}` : `tool-${nid()}`
        setNodes((prev) => {
          if (prev.some((n) => n.key === key)) return prev
          return [...prev, {
            kind: 'tool', key, name: p.tool_name, args: p.args,
            status: 'running', ts: data.ts,
          }]
        })
        break
      }
      case 'tool_call_finished': {
        const hasIndex = p.index != null
        const key = hasIndex ? `tool-${data.turn_id}-${p.index}` : `tool-${nid()}`
        const status = p.success ? 'ok' : (p.blocked ? 'blocked' : 'error')
        setNodes((prev) => {
          const exists = hasIndex && prev.some((n) => n.key === key)
          const next = {
            kind: 'tool', key, name: p.tool_name, args: p.args, status,
            content: p.content, duration: p.duration_ms, error: p.error, ts: data.ts,
          }
          return exists ? prev.map((n) => (n.key === key ? next : n)) : [...prev, next]
        })
        break
      }
      case 'token_update':
        setSnapshot((prev) => ({ ...(prev || {}), tokenLive: p.snapshot }))
        break
      case 'context_update':
        setSnapshot((prev) => ({ ...(prev || {}), context: p.stats }))
        break
      case 'status_update':
        setSnapshot(p.snapshot)
        break
      case 'memory_update':
        setNodes((prev) => [...prev, {
          kind: 'msg', key: nid(), role: 'system', content: `🧠 ${p.message}`, ts: data.ts,
        }])
        break
      case 'session_title':
        if (p.session_id && p.title) {
          setSessions((prev) => prev.map((s) => (
            s.id === p.session_id ? { ...s, title: p.title } : s
          )))
        }
        break
      case 'permission_request':
        setPermission({
          key: p.key, tool_name: p.tool_name, args: p.args,
          reason: p.reason || '', rule: p.rule || '',
        })
        break
      case 'turn_completed':
        setRunning(false)
        break
      case 'turn_aborted':
        setRunning(false)
        setNodes((prev) => [...prev, {
          kind: 'msg', key: nid(), role: 'system',
          content: `🛑 已中断：${p.reason || ''}`, ts: data.ts,
        }])
        break
      case 'error':
        setRunning(false)
        setNodes((prev) => [...prev, {
          kind: 'msg', key: nid(), role: 'system',
          content: `❌ ${p.message || '未知错误'}`, ts: data.ts,
        }])
        break
      default:
        break
    }
  }, [])

  // ── 会话选择 / 连接 ───────────────────────────────
  const selectToken = useRef(0)
  const selectSession = useCallback((id) => {
    if (closeRef.current) closeRef.current()
    const token = ++selectToken.current
    setSid(id)
    setNodes([])
    setPhase('idle')
    setReady(false)
    setSnapshot(null)
    setRunning(false)
    ;(async () => {
      try {
        const res = await api.messages(id)
        if (token !== selectToken.current) return
        setNodes(nodesFromMessages(res.messages || []))
      } catch {
        /* ignore */
      }
      if (token !== selectToken.current) return
      // 历史消息已由 REST 加载，SSE 只订阅实时事件，避免重复
      closeRef.current = connectEvents(id, handleEvent, { replay: false })
    })()
  }, [handleEvent])

  useEffect(() => {
    ;(async () => {
      try {
        let list = await api.listSessions()
        if (!list.length) {
          const s = await api.createSession('新会话')
          list = [s]
        }
        setSessions(list)
        selectSession(list[0].id)
        const st = await api.state()
        setSnapshot(st)
      } catch (e) {
        setError(e.message)
      }
    })()
    return () => closeRef.current && closeRef.current()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // ── 操作 ──────────────────────────────────────────
  const newSession = async () => {
    try {
      const s = await api.createSession('新会话')
      setSessions((prev) => [s, ...prev])
      selectSession(s.id)
      inputRef.current?.focus()
    } catch (e) {
      setError(e.message)
    }
  }

  const removeSession = async (id) => {
    try {
      await api.deleteSession(id)
      const list = sessions.filter((s) => s.id !== id)
      setSessions(list)
      if (sid === id) {
        if (list.length) selectSession(list[0].id)
        else {
          const s = await api.createSession('新会话')
          setSessions([s])
          selectSession(s.id)
        }
      }
    } catch (e) {
      setError(e.message)
    }
  }

  const send = async () => {
    const text = input.trim()
    if (!text || running || !sid) return
    setInput('')
    setRunning(true)
    try {
      const res = await api.sendMessage(sid, text)
      if (res && res.title) {
        setSessions((prev) => prev.map((s) => (
          s.id === sid ? { ...s, title: res.title } : s
        )))
      }
    } catch (e) {
      setError(e.message)
      setRunning(false)
    }
  }

  // ── 会话标题编辑 ──────────────────────────────────
  const startEdit = (e, session) => {
    e.stopPropagation()
    cancelEditRef.current = false
    setEditingId(session.id)
    setEditTitle(session.title || '')
  }

  const commitEdit = async (id) => {
    if (cancelEditRef.current) {
      cancelEditRef.current = false
      return
    }
    const title = editTitle.trim()
    setEditingId(null)
    if (!title) return
    setSessions((prev) => prev.map((s) => (s.id === id ? { ...s, title } : s)))
    try {
      await api.renameSession(id, title)
    } catch (e) {
      setError(e.message)
    }
  }

  const stop = async () => {
    try {
      await api.interrupt(sid)
    } catch {
      /* ignore */
    }
    setRunning(false)
  }

  const onKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault()
      send()
    }
  }

  const resolvePermission = async (allow) => {
    if (!permission) return
    const key = permission.key
    setPermission(null)
    try {
      await api.confirm(sid, key, allow)
    } catch {
      /* ignore */
    }
  }

  const current = sessions.find((s) => s.id === sid)

  return (
    <div className="app">
      {/* ── 侧边栏 ── */}
      <aside className="sidebar">
        <div className="brand">
          <div className="brand-logo">🤖</div>
          <div>
            <div className="brand-name">AutoCoder</div>
            <div className="brand-sub">双 Agent 代码协作</div>
          </div>
        </div>
        <div className="side-actions">
          <button className="btn-new" onClick={newSession}>＋ 新建会话</button>
        </div>
        <div className="session-list">
          {sessions.map((s) => (
            <div
              key={s.id}
              className={`session-item ${s.id === sid ? 'active' : ''}`}
              onClick={() => selectSession(s.id)}
            >
              <span className="dot" />
              {editingId === s.id ? (
                <input
                  className="title-edit"
                  value={editTitle}
                  autoFocus
                  maxLength={60}
                  onClick={(e) => e.stopPropagation()}
                  onDoubleClick={(e) => e.stopPropagation()}
                  onChange={(e) => setEditTitle(e.target.value)}
                  onBlur={() => commitEdit(s.id)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault()
                      e.currentTarget.blur()
                    } else if (e.key === 'Escape') {
                      cancelEditRef.current = true
                      setEditingId(null)
                    }
                  }}
                />
              ) : (
                <span
                  className="title"
                  title={`${s.title}（双击编辑）`}
                  onDoubleClick={(e) => startEdit(e, s)}
                >{s.title}</span>
              )}
              <span
                className="edit"
                onClick={(e) => startEdit(e, s)}
                title="编辑会话名称"
              >✎</span>
              <span
                className="del"
                onClick={(e) => { e.stopPropagation(); removeSession(s.id) }}
                title="删除会话"
              >×</span>
            </div>
          ))}
        </div>
        <div className="side-foot">
          <div>模型：{snapshot?.architect_model || '—'}</div>
          <div>沙箱：{snapshot?.sandbox || '—'}</div>
          <div style={{ marginTop: 6 }}><kbd>Enter</kbd> 发送 · <kbd>Shift+Enter</kbd> 换行</div>
        </div>
      </aside>

      {/* ── 主区 ── */}
      <div className="main">
        <header className="chat-header">
          <span className="title">{current?.title || 'AutoCoder'}</span>
          <div className="spacer" />
          <div className="phase-track">
            {PHASES.map((ph) => (
              <span key={ph.key} className={`phase-chip ${phase === ph.key ? 'on' : ''}`}>
                <span className="pdot" />
                {ph.label}
              </span>
            ))}
          </div>
          {snapshot && (
            <span className="model-badge">{snapshot.coder_model}</span>
          )}
        </header>

        {error && (
          <div style={{ padding: '8px 20px', background: 'rgba(248,113,113,.1)', color: 'var(--danger)', fontSize: 12.5 }}>
            ⚠ {error}
            <span style={{ float: 'right', cursor: 'pointer' }} onClick={() => setError('')}>×</span>
          </div>
        )}

        <MessageStream nodes={nodes} running={running} ready={ready} />

        <div className="composer-wrap">
          <div className="composer">
            <textarea
              ref={inputRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={onKeyDown}
              placeholder={running ? '执行中…可点击「停止」中断' : '输入任务，例如：写一个番茄钟网页'}
              rows={2}
              disabled={!sid}
            />
            <div className="composer-row">
              <span className="composer-hint">
                {running ? 'Agent 正在执行，可中断' : 'Architect 规划 · Coder 执行'}
              </span>
              {running ? (
                <button className="btn-send btn-stop" onClick={stop}>■ 停止</button>
              ) : (
                <button className="btn-send" onClick={send} disabled={!input.trim()}>
                  ➤ 发送
                </button>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* ── 右侧状态栏 ── */}
      <StatusPanel snapshot={snapshot} sid={sid} />

      {/* ── 审批确认弹窗 ── */}
      {permission && (
        <div style={{
          position: 'fixed', inset: 0, background: 'rgba(0,0,0,.55)',
          display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 100,
        }}>
          <div style={{
            width: 460, maxWidth: '92vw', background: 'var(--panel)',
            border: '1px solid var(--border)', borderRadius: 14, padding: 22,
          }}>
            <div style={{ fontSize: 16, fontWeight: 700, marginBottom: 10 }}>
              ⚠️ 需要你的确认
            </div>
            <div style={{ color: 'var(--text-dim)', fontSize: 13, marginBottom: 10 }}>
              {permission.reason || '该操作需要授权'}
            </div>
            <div style={{
              fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--warn)',
              marginBottom: 8,
            }}>
              {permission.tool_name}
            </div>
            <pre style={{
              background: 'var(--bg)', border: '1px solid var(--border-soft)',
              borderRadius: 8, padding: 10, fontSize: 11.5, maxHeight: 200,
              overflow: 'auto', color: 'var(--text-dim)', margin: '0 0 16px',
            }}>
              {JSON.stringify(permission.args, null, 2)}
            </pre>
            <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
              <button className="btn-send btn-stop" onClick={() => resolvePermission(false)}>
                拒绝
              </button>
              <button className="btn-send" onClick={() => resolvePermission(true)}>
                允许
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
