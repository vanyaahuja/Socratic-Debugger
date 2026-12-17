// In local dev, http://localhost:8000 works. In a cloud IDE (Codespaces,
// Gitpod, etc.) the backend is served on its own forwarded/public URL, not
// literally "localhost" from the browser's perspective -- set
// VITE_API_URL (in a .env file, or in the cloud IDE's env panel) to that
// forwarded URL, e.g. https://<your-space>-8000.app.github.dev
const BASE_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000'

async function request(path, options = {}) {
  const res = await fetch(`${BASE_URL}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  })
  if (!res.ok) {
    const detail = await res.text()
    throw new Error(`${res.status}: ${detail}`)
  }
  return res.json()
}

export const api = {
  listProblems: () => request('/problems'),
  getProblem: (id) => request(`/problems/${id}`),
  startSession: (userId, problemId) =>
    request('/sessions', {
      method: 'POST',
      body: JSON.stringify({ user_id: userId, problem_id: problemId }),
    }),
  runCode: (sessionId, language, code) =>
    request('/attempts', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, language, code }),
    }),
  submitAttempt: (sessionId, language, code) =>
    request('/attempts/submit', {
      method: 'POST',
      body: JSON.stringify({ session_id: sessionId, language, code }),
    }),
  requestHint: (attemptId) =>
    request(`/attempts/${attemptId}/hint`, { method: 'POST' }),
  submitReasoning: (attemptId, studentResponse) =>
    request(`/attempts/${attemptId}/reasoning`, {
      method: 'POST',
      body: JSON.stringify({ attempt_id: attemptId, student_response: studentResponse }),
    }),
  getProgress: (userId) => request(`/users/${userId}/progress`),
}


// ---------------------------------------------------------------------------
// Chrome-extension API (/ext/*). Each request uses the signed-in account's
// opaque session token. Legacy profile tokens are used only by explicit import.
// apiBase can override VITE_API_URL; the backend must be permitted in manifest.
// ---------------------------------------------------------------------------
export async function extConfig() {
  const stored = await chrome.storage.local.get(['apiBase', 'accountSession'])
  const base = (stored.apiBase || import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/$/, '')
  const url = new URL(base)
  if (url.protocol !== 'https:' && !(url.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(url.hostname))) throw new Error('Backend requires HTTPS outside local development.')
  if (url.username || url.password || url.search || url.hash) throw new Error('Invalid backend URL.')
  return { base, token: stored.accountSession?.token }
}

async function extRequest(path, { method = 'GET', body } = {}) {
  const { base, token } = await extConfig()
  if (!token) throw new Error("Sign in to your account.")
  let res
  try {
    res = await fetch(`${base}/ext${path}`, {
      method,
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new Error(`Can't reach the Socratic Debugger backend at ${base}. Is it running?`)
  }
  if (res.status === 401) {
    const stored = await chrome.storage.local.get('accountSession')
    if (stored.accountSession?.token === token) {
      await chrome.storage.local.remove('accountSession')
      window.dispatchEvent(new Event('socratic-account-changed'))
    }
  }
  if (!res.ok) {
    let detail = `${res.status}`
    try {
      const j = await res.json()
      detail = typeof j.detail === 'string' ? j.detail : JSON.stringify(j.detail)
    } catch { /* keep status */ }
    const err = new Error(detail)
    err.status = res.status
    throw err
  }
  return res.json()
}

const qs = (params) => {
  const u = new URLSearchParams()
  Object.entries(params).forEach(([k, v]) => v && u.set(k, v))
  const s = u.toString()
  return s ? `?${s}` : ''
}

export const extApi = {
  journal: () => extRequest('/journal'),
  generateJournal: (id) => extRequest(`/journal/${id}/generate`, { method: 'POST' }),
  patchJournal: (id, patch) => extRequest(`/journal/${id}`, { method: 'PATCH', body: patch }),
  analyze: (payload) => extRequest('/analyze', { method: 'POST', body: payload }),
  reply: (sessionId, message, statement) =>
    extRequest(`/session/${sessionId}/reply`, { method: 'POST', body: { message, statement } }),
  sessionBySlug: (slug) => extRequest(`/session/by-slug/${slug}`),
  mistakes: (params = {}) => extRequest(`/mistakes${qs(params)}`),
  patchMistake: (id, patch) => extRequest(`/mistakes/${id}`, { method: 'PATCH', body: patch }),
  deleteMistake: (id) => extRequest(`/mistakes/${id}`, { method: 'DELETE' }),
  explain: (id, mode) => extRequest(`/mistakes/${id}/explain`, { method: 'POST', body: { mode } }),
  patterns: () => extRequest('/patterns'),
  summary: () => extRequest('/summary'),
  deleteHistory: () => extRequest('/history', { method: 'DELETE' }),
}
