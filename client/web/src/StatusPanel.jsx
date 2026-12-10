import React, { useEffect, useState } from 'react'
import { api } from './api'

function TokenSection({ snapshot }) {
  const t = snapshot?.token || {}
  const live = snapshot?.tokenLive || {}
  const window_ = t.window || live.limit || 32768
  const used = live.total != null ? live.total : (t.cum_input || 0) + (t.cum_output || 0)
  const pct = Math.min(100, window_ ? (used / window_) * 100 : 0)

  return (
    <div className="sb-section">
      <div className="sb-title">📊 Token</div>
      <div className="token-bar">
        <div className="token-fill" style={{ width: `${pct}%` }} />
      </div>
      <div className="token-meta">
        <span>{used.toLocaleString()} / {window_.toLocaleString()}</span>
        <span>{pct.toFixed(1)}%</span>
      </div>
      <div style={{ marginTop: 10 }}>
        <div className="kv"><span>累计输入</span><b>{(t.cum_input || 0).toLocaleString()}</b></div>
        <div className="kv"><span>累计输出</span><b>{(t.cum_output || 0).toLocaleString()}</b></div>
        <div className="kv"><span>API 调用</span><b>{t.api_calls || 0}</b></div>
        {live.api_calls != null && <div className="kv"><span>本次调用</span><b>{live.api_calls}</b></div>}
      </div>
    </div>
  )
}

function ContextSection({ snapshot }) {
  const c = snapshot?.context || {}
  return (
    <div className="sb-section">
      <div className="sb-title">🧭 上下文</div>
      <div className="kv"><span>已读文件</span><b>{c.files_read || 0}</b></div>
      <div className="kv"><span>过期 (stale)</span><b>{c.files_stale || 0}</b></div>
      <div className="kv"><span>改而未读</span><b>{c.changed_unread || 0}</b></div>
      <div className="kv"><span>工具调用</span><b>{c.tool_calls_total || 0}</b></div>
      <div className="kv"><span>已列目录</span><b>{c.dirs_listed || 0}</b></div>
    </div>
  )
}

function WorkspaceSection({ snapshot, sid }) {
  const [path, setPath] = useState('.')
  const [items, setItems] = useState([])
  const [file, setFile] = useState(null)
  const workspace = snapshot?.workspace

  const load = async (p) => {
    try {
      const r = await api.listFiles(sid, p)
      if (r.items) {
        setPath(p)
        setItems(r.items)
        setFile(null)
      } else if (r.file) {
        setFile({ path: p, content: r.content })
      }
    } catch {
      /* ignore */
    }
  }

  useEffect(() => {
    if (workspace) load('.') // eslint-disable-line react-hooks/exhaustive-deps
  }, [workspace])

  const open = async (item) => {
    if (item.dir) {
      const next = path === '.' ? item.name : `${path}/${item.name}`
      load(next)
    } else {
      const fp = path === '.' ? item.name : `${path}/${item.name}`
      try {
        const r = await api.readFile(sid, fp)
        setFile(r)
      } catch {
        /* ignore */
      }
    }
  }

  return (
    <div className="sb-section">
      <div className="sb-title">📁 工作区</div>
      <div className="file-tree">
        {path !== '.' && (
          <div className="file-row" onClick={() => {
            const parts = path.split('/')
            parts.pop()
            load(parts.join('/') || '.')
          }}>
            <span>↩</span><span>..</span>
          </div>
        )}
        {items.map((it) => (
          <div key={it.name} className={`file-row ${it.dir ? 'dir' : ''}`} onClick={() => open(it)}>
            <span>{it.dir ? '📂' : '📄'}</span>
            <span>{it.name}</span>
            {!it.dir && it.size > 0 && <span className="fsize">{it.size}B</span>}
          </div>
        ))}
        {!items.length && <div style={{ color: 'var(--text-faint)', padding: '4px 6px' }}>（空）</div>}
      </div>
      {file && (
        <div className="file-view">
          <div style={{ color: 'var(--accent)', marginBottom: 6 }}>{file.path}</div>
          {file.content || '（空文件）'}
        </div>
      )}
    </div>
  )
}

function MemorySection({ sid }) {
  const [summary, setSummary] = useState('')

  useEffect(() => {
    if (!sid) return
    api.memorySummary(sid).then((r) => setSummary(r.summary || '')).catch(() => {})
  }, [sid])

  return (
    <div className="sb-section">
      <div className="sb-title">🧠 长期记忆</div>
      {summary
        ? <div className="mem-summary">{summary}</div>
        : <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>暂无记忆摘要</div>}
    </div>
  )
}

function SnapshotSection({ sid }) {
  const [paths, setPaths] = useState('')
  const [items, setItems] = useState([])

  const refresh = () =>
    api.listSnapshots(sid).then((r) => setItems(r.items || [])).catch(() => {})

  useEffect(() => {
    if (sid) refresh()
  }, [sid])

  const snap = async () => {
    const ps = paths.split(/[,\s]+/).filter(Boolean)
    if (!ps.length) return
    await api.createSnapshot(sid, ps, 'manual')
    refresh()
  }

  const rb = async (id) => {
    await api.rollback(sid, id)
    refresh()
  }

  return (
    <div className="sb-section">
      <div className="sb-title">📸 快照 / 回滚</div>
      <div style={{ display: 'flex', gap: 6, marginBottom: 8 }}>
        <input
          value={paths}
          onChange={(e) => setPaths(e.target.value)}
          placeholder="file1, file2"
          style={{
            flex: 1, minWidth: 0, background: 'var(--bg)',
            border: '1px solid var(--border)', borderRadius: 6,
            color: 'var(--text)', padding: '5px 8px', fontSize: 12,
          }}
        />
        <button className="btn-new" style={{ width: 'auto', padding: '5px 10px' }} onClick={snap}>
          打快照
        </button>
      </div>
      {items.slice(0, 8).map((it) => (
        <div key={it.id} style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11.5, padding: '3px 0' }}>
          <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap', color: 'var(--text-dim)' }}>
            {it.label || it.id}
          </span>
          <button
            onClick={() => rb(it.id)}
            style={{
              background: 'var(--panel-2)', border: '1px solid var(--border)',
              borderRadius: 6, color: 'var(--text-dim)', cursor: 'pointer',
              fontSize: 11, padding: '2px 8px',
            }}
          >
            回滚
          </button>
        </div>
      ))}
      {!items.length && <div style={{ color: 'var(--text-faint)', fontSize: 12 }}>暂无快照</div>}
    </div>
  )
}

export default function StatusPanel({ snapshot, sid }) {
  return (
    <aside className="statusbar">
      <TokenSection snapshot={snapshot} />
      <ContextSection snapshot={snapshot} />
      <WorkspaceSection snapshot={snapshot} sid={sid} />
      <SnapshotSection sid={sid} />
      <MemorySection sid={sid} />
    </aside>
  )
}
