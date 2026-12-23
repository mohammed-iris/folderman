async function req(method, url, body) {
  const r = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(data.detail || `${r.status} ${r.statusText}`)
  return data
}

export const api = {
  status: () => req('GET', '/api/status'),
  browse: (path = '') => req('GET', `/api/browse?path=${encodeURIComponent(path)}`),
  startScan: (body) => req('POST', '/api/scans', body),
  scans: () => req('GET', '/api/scans'),
  scan: (id) => req('GET', `/api/scans/${id}`),
  cancel: (id) => req('POST', `/api/scans/${id}/cancel`),
  suggestions: (id) => req('GET', `/api/scans/${id}/suggestions`),
  suggestion: (id) => req('GET', `/api/suggestions/${id}`),
  patch: (id, body) => req('PATCH', `/api/suggestions/${id}`, body),
  bulkStatus: (ids, status) => req('POST', '/api/suggestions/status', { ids, status }),
  apply: (scanId, dryRun) => req('POST', `/api/scans/${scanId}/apply`, { dry_run: dryRun }),
  batches: () => req('GET', '/api/batches'),
  undo: (id) => req('POST', `/api/batches/${id}/undo`),
}
