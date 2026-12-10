import React, { useEffect, useRef, useState } from 'react'

const ROLE_META = {
  user: { icon: '🧑', label: '你' },
  architect: { icon: '🏛️', label: 'Architect' },
  coder: { icon: '💻', label: 'Coder' },
  coder_report: { icon: '📋', label: 'Coder Report' },
  system: { icon: '⚙️', label: 'System' },
}

const TOOL_ICONS = {
  mcp_list_dir: '📂', mcp_read_file: '📖', mcp_find_files: '🔎',
  mcp_search_files: '🔍', mcp_write_file: '📝', mcp_write_files: '📝',
  mcp_append_file: '➕', mcp_apply_patch: '🩹', mcp_delete_file: '🗑️',
  mcp_create_directory: '📁', mcp_move_file: '↔️', mcp_move_files: '↔️',
  mcp_execute_bash: '⚡', mcp_git_status: '🔀', mcp_git_diff: '🔀',
  rag_search: '🌐', memories_search: '🧠', memories_read: '🧠',
  memories_list: '🧠', add_ad_hoc_note: '🧠',
}

function fmtTime(ts) {
  if (!ts) return ''
  const d = new Date(ts * 1000)
  return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function ToolCard({ node }) {
  const [open, setOpen] = useState(node.status === 'running')
  const icon = TOOL_ICONS[node.name] || '🔧'
  const statusText = {
    running: '执行中…', ok: '✓ 成功', error: '✗ 失败', blocked: '🚫 已拦截',
  }[node.status] || node.status

  return (
    <div className={`tool-card ${node.status} ${open ? 'open' : ''}`}>
      <div className="tool-head" onClick={() => setOpen((o) => !o)}>
        <span className="tool-icon">{icon}</span>
        <span className="tool-name">{node.name}</span>
        <span className="tool-status">
          {node.duration != null && (
            <span className="dur">{node.duration.toFixed(0)}ms</span>
          )}
          <span>{statusText}</span>
          <span className="tool-chevron">▶</span>
        </span>
      </div>
      <div className="tool-body">
        {node.args && Object.keys(node.args).length > 0 && (
          <div className="tool-sec">
            <div className="tool-sec-label">参数</div>
            <pre>{JSON.stringify(node.args, null, 2)}</pre>
          </div>
        )}
        {node.content && (
          <div className="tool-sec">
            <div className="tool-sec-label">结果</div>
            <pre className={node.status === 'ok' ? 'result-ok' : node.status === 'running' ? '' : 'result-error'}>
              {node.content}
            </pre>
          </div>
        )}
        {node.error && node.status !== 'ok' && (
          <div className="tool-sec">
            <div className="tool-sec-label">错误</div>
            <pre className="result-error">{node.error}</pre>
          </div>
        )}
      </div>
    </div>
  )
}

export default function MessageStream({ nodes, running, ready }) {
  const ref = useRef(null)

  useEffect(() => {
    if (ref.current) {
      ref.current.scrollTop = ref.current.scrollHeight
    }
  }, [nodes, running])

  if (!nodes.length) {
    return (
      <div className="stream">
        <div className="empty">
          <div className="big">🤖</div>
          <h2>开始一个任务</h2>
          <p>Architect 负责规划与审查，Coder 负责执行与写码。<br />输入需求，或试试「分析当前项目结构」。</p>
          {!ready && <p style={{ color: 'var(--accent)' }}>正在连接服务…</p>}
        </div>
      </div>
    )
  }

  return (
    <div className="stream" ref={ref}>
      <div className="stream-inner">
        {nodes.map((n) => {
          if (n.kind === 'divider') {
            return (
              <div className="turn-divider" key={n.key}>{n.text}</div>
            )
          }
          if (n.kind === 'tool') {
            return <ToolCard key={n.key} node={n} />
          }
          const meta = ROLE_META[n.role] || ROLE_META.system
          return (
            <div className={`msg ${n.role}`} key={n.key}>
              <div className="avatar">{meta.icon}</div>
              <div className="bubble">
                <div className="bubble-head">
                  <span className="bubble-role">{meta.label}</span>
                  <span className="bubble-time">{fmtTime(n.ts)}</span>
                </div>
                <div className="bubble-body">{n.content}</div>
              </div>
            </div>
          )
        })}
        {running && (
          <div className="status-line">
            <span className="k">●</span> 执行中…
          </div>
        )}
      </div>
    </div>
  )
}
