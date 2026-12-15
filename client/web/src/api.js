// 后端 REST + SSE 封装
const BASE = '/api'

async function req(path, options = {}) {
  const res = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  })
  if (!res.ok) {
    let msg = res.statusText
    try {
      const j = await res.json()
      msg = j.error || j.detail || msg
    } catch {
      /* ignore */
    }
    throw new Error(msg)
  }
  return res.json()
}

export const api = {
  health: () => req('/health'),
  listSessions: () => req('/sessions'),
  createSession: (title = '新会话') =>
    req('/sessions', { method: 'POST', body: JSON.stringify({ title }) }),
  deleteSession: (id) => req(`/sessions/${id}`, { method: 'DELETE' }),
  sendMessage: (id, content) =>
    req(`/sessions/${id}/messages`, { method: 'POST', body: JSON.stringify({ content }) }),
  interrupt: (id) => req(`/sessions/${id}/interrupt`, { method: 'POST' }),
  confirm: (id, key, allow) =>
    req(`/sessions/${id}/confirm`, { method: 'POST', body: JSON.stringify({ key, allow }) }),
  renameSession: (id, title) =>
    req(`/sessions/${id}/title`, { method: 'POST', body: JSON.stringify({ content: title }) }),
  state: (sid) => req(sid ? `/state?sid=${sid}` : '/state'),
  messages: (sid) => req(`/sessions/${sid}/messages`),
  listFiles: (sid, path = '.') => req(`/files?sid=${sid}&path=${encodeURIComponent(path)}`),
  readFile: (sid, path) => req(`/file?sid=${sid}&path=${encodeURIComponent(path)}`),
  memories: (sid, path = '') => req(`/memories?sid=${sid}&path=${encodeURIComponent(path)}`),
  memorySummary: (sid) => req(`/memory_summary?sid=${sid}`),
  listSnapshots: (sid) => req(`/sessions/${sid}/snapshots`),
  createSnapshot: (sid, paths, label = '') =>
    req(`/sessions/${sid}/snapshot`, { method: 'POST', body: JSON.stringify({ paths, label }) }),
  rollback: (sid, snapshot_id) =>
    req(`/sessions/${sid}/rollback`, { method: 'POST', body: JSON.stringify({ snapshot_id }) }),
  trace: (sid) => req(`/sessions/${sid}/trace`),
}

export const EVENT_TYPES = [
  'ready', 'turn_started', 'turn_completed', 'turn_aborted', 'error',
  'phase_changed', 'agent_message', 'stream_delta',
  'tool_call_started', 'tool_call_finished', 'permission_request',
  'token_update', 'context_update', 'memory_update', 'status', 'status_update',
  'session_title',
]

// 建立 SSE 连接，按事件类型分发到 onEvent(type, data)
export function connectEvents(sid, onEvent, { replay = true } = {}) {
  const es = new EventSource(`${BASE}/sessions/${sid}/events${replay ? '' : '?replay=0'}`)
  for (const t of EVENT_TYPES) {
    es.addEventListener(t, (e) => {
      let data = {}
      try {
        data = JSON.parse(e.data)
      } catch {
        data = { raw: e.data }
      }
      onEvent(t, data)
    })
  }
  es.onerror = () => {
    onEvent('error', { message: 'SSE 连接中断' })
  }
  return () => es.close()
}
