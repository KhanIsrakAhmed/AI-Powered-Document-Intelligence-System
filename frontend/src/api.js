const KEY = () => localStorage.getItem('docintel_api_key') || ''

async function req(path, opts = {}) {
  const headers = { ...(opts.headers || {}) }
  if (KEY()) headers['X-API-Key'] = KEY()
  const r = await fetch(path, { ...opts, headers })
  if (!r.ok) {
    let msg = r.statusText
    try { msg = (await r.json()).detail || msg } catch { /* ignore */ }
    throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg))
  }
  return r.json()
}

export const api = {
  upload: (files) => {
    const fd = new FormData()
    for (const f of files) fd.append('files', f)
    return req('/api/documents', { method: 'POST', body: fd })
  },
  documents: () => req('/api/documents'),
  document: (id) => req(`/api/documents/${id}`),
  pages: (id, offset = 0) => req(`/api/documents/${id}/pages?offset=${offset}&limit=20`),
  reprocess: (id) => req(`/api/documents/${id}/reprocess`, { method: 'POST' }),
  reprocessFailed: () => req('/api/jobs/reprocess-failed', { method: 'POST' }),
  remove: (id) => req(`/api/documents/${id}`, { method: 'DELETE' }),
  correct: (id, body) => req(`/api/invoices/${id}`, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  }),
  search: (params) => req('/api/search?' + new URLSearchParams(
    Object.fromEntries(Object.entries(params).filter(([, v]) => v !== '' && v != null)))),
  reconcile: () => req('/api/reconcile'),
  stats: () => req('/api/stats'),
  fileUrl: (id) => `/api/documents/${id}/file`,
}
