import React, { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from './api.js'

const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString() : '')
const joinPath = (folder, name, ext) => [folder, `${name}${ext || ''}`].filter(Boolean).join('/')
const currentFolder = (rel) => rel.split('/').slice(0, -1).join('/')
const unchanged = (s) => joinPath(s.folder, s.new_name, s.ext) === s.rel_path

export default function App() {
  const [tab, setTab] = useState('review')
  const [status, setStatus] = useState(null)
  const [scanId, setScanId] = useState(null)
  const [error, setError] = useState('')

  const refreshStatus = useCallback(() => api.status().then(setStatus).catch((e) => setError(e.message)), [])
  useEffect(() => { refreshStatus() }, [refreshStatus])

  return (
    <div className="app">
      <header>
        <h1>folderman</h1>
        <nav>
          <button className={tab === 'review' ? 'on' : ''} onClick={() => setTab('review')}>Review</button>
          <button className={tab === 'history' ? 'on' : ''} onClick={() => setTab('history')}>History &amp; undo</button>
        </nav>
        <ModelStatus status={status} onRefresh={refreshStatus} />
      </header>
      {error && <button className="banner err" title="Dismiss" onClick={() => setError('')}>{error}</button>}
      {tab === 'review' ? (
        <>
          <ScanPanel status={status} scanId={scanId} setScanId={setScanId} setError={setError} />
          {scanId && <Review scanId={scanId} setError={setError} goHistory={() => setTab('history')} />}
        </>
      ) : (
        <History setError={setError} />
      )}
    </div>
  )
}

function ModelStatus({ status, onRefresh }) {
  if (!status) return <div className="pill">Checking model…</div>
  return (
    <button className={`pill ${status.llm_ok ? 'ok' : 'bad'}`} title={status.llm_error || status.llm_url} onClick={onRefresh}>
      {status.llm_ok ? `● ${status.model}` : `● Model server unreachable (${status.llm_url})`}
    </button>
  )
}

function ScanPanel({ status, scanId, setScanId, setError }) {
  const [browse, setBrowse] = useState(null)
  const [root, setRoot] = useState('')
  const [opts, setOpts] = useState({ max_files: 200, use_images: true, include_hidden: false, consolidate: true })
  const [scans, setScans] = useState([])
  const [scan, setScan] = useState(null)

  const go = (p) => api.browse(p).then(setBrowse).catch((e) => setError(e.message))
  useEffect(() => { go('') }, [])
  useEffect(() => { api.scans().then(setScans).catch((e) => setError(e.message)) }, [scanId])

  useEffect(() => {
    if (!scanId) return
    let stop = false
    const tick = async () => {
      let s
      try { s = await api.scan(scanId) } catch { if (!stop) setTimeout(tick, 3000); return }  // server busy or restarting
      if (stop) return
      setScan(s)
      if (s.status === 'running') setTimeout(tick, 1000)
      else api.scans().then(setScans).catch(() => {})
    }
    tick()
    return () => { stop = true }
  }, [scanId])

  const start = async () => {
    try {
      const s = await api.startScan({ root: root || browse?.path, ...opts })
      setScanId(s.id)
    } catch (e) { setError(e.message) }
  }

  return (
    <section className="card">
      <h2>1. Pick a folder</h2>
      <div className="browser">
        <div className="crumbs">
          <strong>{browse?.path || 'Mounted folders'}</strong>
          {browse?.parent !== null && browse?.path && <button onClick={() => go(browse.parent)}>↑ Up</button>}
        </div>
        <ul>
          {browse?.dirs.map((d) => (
            <li key={d}>
              <button className="link" onClick={() => { go(d); setRoot(d) }}>📁 {d.split('/').pop() || d}</button>
            </li>
          ))}
          {browse && !browse.dirs.length && <li className="muted">No sub-folders</li>}
        </ul>
      </div>
      <div className="row">
        <label>Folder <input value={root || browse?.path || ''} onChange={(e) => setRoot(e.target.value)} placeholder="/data/…" /></label>
        <label>Max files <input type="number" value={opts.max_files} min={1} max={5000} onChange={(e) => setOpts({ ...opts, max_files: +e.target.value })} /></label>
        <label className="chk"><input type="checkbox" checked={opts.use_images} onChange={(e) => setOpts({ ...opts, use_images: e.target.checked })} /> Let the model look at images</label>
        <label className="chk"><input type="checkbox" checked={opts.consolidate} onChange={(e) => setOpts({ ...opts, consolidate: e.target.checked })} /> Tidy the folder tree</label>
        <label className="chk"><input type="checkbox" checked={opts.include_hidden} onChange={(e) => setOpts({ ...opts, include_hidden: e.target.checked })} /> Include hidden files</label>
        <button className="primary" disabled={!status?.llm_ok || scan?.status === 'running' || !(root || browse?.path)} onClick={start}>Scan</button>
      </div>
      <p className="muted small">Scanning only reads files. Nothing is renamed or moved until you approve it and press Apply.</p>
      {scans.length > 0 && (
        <div className="row">
          <label>Earlier scans
            <select value={scanId || ''} onChange={(e) => setScanId(+e.target.value || null)}>
              <option value="">—</option>
              {scans.map((s) => <option key={s.id} value={s.id}>#{s.id} {s.root} · {s.status} · {fmtTime(s.started_at)}</option>)}
            </select>
          </label>
        </div>
      )}
      {scan && <ScanProgress scan={scan} />}
    </section>
  )
}

function ScanProgress({ scan }) {
  const pct = scan.total ? Math.round((100 * scan.done) / scan.total) : 0
  return (
    <div className="progress">
      <div className="bar"><div style={{ width: `${scan.status === 'running' ? pct : 100}%` }} /></div>
      <span>
        Scan #{scan.id} · {scan.status} · {scan.done}/{scan.total} files {scan.model && `· model ${scan.model}`}
        {scan.status === 'running' && <button onClick={() => api.cancel(scan.id).catch(() => {})}>Cancel</button>}
      </span>
      {scan.error && <div className="banner err">{scan.error}</div>}
    </div>
  )
}

function Review({ scanId, setError, goHistory }) {
  const [scan, setScan] = useState(null)
  const [items, setItems] = useState([])
  const [filter, setFilter] = useState('all')
  const [selected, setSelected] = useState(new Set())
  const [open, setOpen] = useState(null)
  const [preview, setPreview] = useState(null)

  const load = useCallback(async () => {
    const [s, list] = await Promise.all([api.scan(scanId), api.suggestions(scanId)])
    setScan(s)
    setItems(list)
    return s
  }, [scanId])

  useEffect(() => {
    let stop = false
    const tick = async () => {
      let s
      try { s = await load() } catch { if (!stop) setTimeout(tick, 3000); return }
      if (!stop && s.status === 'running') setTimeout(tick, 2000)
    }
    tick()
    return () => { stop = true }
  }, [load])

  const shown = useMemo(() => items.filter((s) => {
    if (filter === 'all') return true
    if (filter === 'nochange') return unchanged(s)
    if (filter === 'low') return s.confidence < 0.5 && s.status !== 'error'
    return s.status === filter
  }), [items, filter])

  const update = (s) => setItems((xs) => xs.map((x) => (x.id === s.id ? s : x)))
  const setStatusFor = async (ids, status) => {
    try {
      await api.bulkStatus(ids, status)
      setSelected(new Set())
      await load()
    } catch (e) { setError(e.message) }
  }
  const counts = useMemo(() => items.reduce((c, s) => ({ ...c, [s.status]: (c[s.status] || 0) + 1 }), {}), [items])

  const doPreview = async () => {
    try { setPreview(await api.apply(scanId, true)) } catch (e) { setError(e.message) }
  }
  const doApply = async () => {
    try {
      const r = await api.apply(scanId, false)
      setPreview({ ...r, done: true })
      load()
    } catch (e) { setError(e.message) }
  }

  if (!scan) return null
  return (
    <>
      <TreeCard scan={scan} items={items} />
      <section className="card">
        <h2>3. Review each suggestion</h2>
        <div className="toolbar">
          <div className="filters">
            {[['all', 'All'], ['pending', 'To review'], ['approved', 'Approved'], ['rejected', 'Rejected'], ['low', 'Low confidence'], ['error', 'Model errors'], ['applied', 'Applied'], ['nochange', 'No change']].map(([k, l]) => (
              <button key={k} className={filter === k ? 'on' : ''} onClick={() => setFilter(k)}>
                {l}{counts[k] ? ` (${counts[k]})` : ''}
              </button>
            ))}
          </div>
          <div className="actions">
            <button disabled={!selected.size} onClick={() => setStatusFor([...selected], 'approved')}>Approve selected</button>
            <button disabled={!selected.size} onClick={() => setStatusFor([...selected], 'rejected')}>Reject selected</button>
            <button onClick={() => setStatusFor(items.filter((s) => s.status === 'pending' && s.confidence >= 0.8 && !unchanged(s)).map((s) => s.id), 'approved')}>
              Approve all ≥ 80% confidence
            </button>
            <button className="primary" disabled={!counts.approved} onClick={doPreview}>Preview {counts.approved || 0} changes…</button>
          </div>
        </div>
        <div className="scroll">
        <table className="sugs">
          <thead>
            <tr>
              <th><input type="checkbox" aria-label="Select all" checked={shown.length > 0 && shown.every((s) => selected.has(s.id))}
                onChange={(e) => setSelected(new Set(e.target.checked ? shown.map((s) => s.id) : []))} /></th>
              <th>Now</th><th>Suggested folder</th><th>Suggested name</th><th>Confidence</th><th>Status</th><th></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((s) => (
              <React.Fragment key={s.id}>
                <Row s={s} selected={selected.has(s.id)} isOpen={open === s.id}
                  onSelect={(v) => setSelected((old) => { const n = new Set(old); v ? n.add(s.id) : n.delete(s.id); return n })}
                  onToggle={() => setOpen(open === s.id ? null : s.id)} onChange={update} setError={setError} />
                {open === s.id && <tr className="detail"><td colSpan={7}><Detail id={s.id} /></td></tr>}
              </React.Fragment>
            ))}
            {!shown.length && <tr><td colSpan={7} className="muted">{scan.status === 'running' ? 'Waiting for the model…' : 'Nothing here.'}</td></tr>}
          </tbody>
        </table>
        </div>
      </section>
      {preview && <ApplyModal preview={preview} onApply={doApply} onClose={() => setPreview(null)} goHistory={goHistory} />}
    </>
  )
}

function Row({ s, selected, isOpen, onSelect, onToggle, onChange, setError }) {
  const [name, setName] = useState(s.new_name)
  const [folder, setFolder] = useState(s.folder)
  useEffect(() => { setName(s.new_name); setFolder(s.folder) }, [s.new_name, s.folder])
  const locked = s.status === 'applied'
  const save = async (body) => {
    try { onChange(await api.patch(s.id, body)) } catch (e) { setError(e.message) }
  }
  const pct = Math.round(s.confidence * 100)
  return (
    <tr className={`st-${s.status} ${unchanged(s) ? 'same' : ''}`}>
      <td><input type="checkbox" aria-label={`Select ${s.rel_path}`} checked={selected} onChange={(e) => onSelect(e.target.checked)} /></td>
      <td className="path" title={s.rel_path}>{s.rel_path}</td>
      <td>
        <input aria-label="Suggested folder" value={folder} disabled={locked} onChange={(e) => setFolder(e.target.value)}
          onBlur={() => folder !== s.folder && save({ folder })} placeholder="(root)" />
        {s.folder !== s.model_folder && <div className="small muted">model said: {s.model_folder || '(root)'}</div>}
      </td>
      <td>
        <div className="namecell">
          <input aria-label="Suggested name" value={name} disabled={locked} onChange={(e) => setName(e.target.value)} onBlur={() => name !== s.new_name && save({ new_name: name })} />
          <span className="ext">{s.ext}</span>
        </div>
        {s.edited ? <div className="small muted">edited by you</div> : null}
      </td>
      <td>{s.status === 'error' ? '—' : <span className={`conf ${pct >= 80 ? 'hi' : pct >= 50 ? 'mid' : 'lo'}`}>{pct}%</span>}</td>
      <td>
        {locked ? <span className="tag applied">applied</span> : s.status === 'error' ? <span className="tag error" title={s.error}>model error</span> : (
          <span className="seg">
            <button aria-label="Approve" aria-pressed={s.status === 'approved'} className={s.status === 'approved' ? 'on ok' : ''} onClick={() => save({ status: s.status === 'approved' ? 'pending' : 'approved' })}>✓</button>
            <button aria-label="Reject" aria-pressed={s.status === 'rejected'} className={s.status === 'rejected' ? 'on no' : ''} onClick={() => save({ status: s.status === 'rejected' ? 'pending' : 'rejected' })}>✕</button>
          </span>
        )}
      </td>
      <td><button className="link" onClick={onToggle}>{isOpen ? 'Hide' : 'Why?'}</button></td>
    </tr>
  )
}

function Detail({ id }) {
  const [d, setD] = useState(null)
  useEffect(() => { api.suggestion(id).then(setD).catch((e) => setD({ failed: e.message })) }, [id])
  if (!d) return <div className="muted">Loading…</div>
  if (d.failed) return <div className="err">{d.failed}</div>
  const t = d.transcript || {}
  const inp = d.inputs || {}
  return (
    <div className="why">
      <div className="col">
        <h4>Why the model suggested this</h4>
        {d.error ? <p className="err">{d.error}</p> : <p>{d.reason || <span className="muted">No reason given.</span>}</p>}
        {d.evidence.length > 0 && (<><h5>Evidence it cited</h5><ul>{d.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul></>)}
        <h5>Model's original answer</h5>
        <code>{joinPath(d.model_folder, d.model_name, d.ext)}</code>
        {d.folder !== d.model_folder && <p className="small muted">Folder changed to “{d.folder}” by the tree tidy-up (see section 2).</p>}
        {d.edited ? <p className="small muted">You edited this suggestion.</p> : null}
        <p className="small muted">Model: {t.model || '?'} {d.from_cache ? '· reused from cache (same file seen before)' : ''}</p>
      </div>
      <div className="col">
        <h4>What the model saw</h4>
        <table className="kv">
          <tbody>
            <tr><td>File</td><td>{inp.name}</td></tr>
            <tr><td>Type</td><td>{inp.kind} · {inp.size} bytes</td></tr>
            <tr><td>Modified</td><td>{inp.modified}</td></tr>
            {Object.entries(inp.metadata || {}).map(([k, v]) => <tr key={k}><td>{k}</td><td>{String(v)}</td></tr>)}
          </tbody>
        </table>
        {d.thumbnail && <><h5>Image sent to the model</h5><img className="thumb" src={d.thumbnail} alt="thumbnail sent to model" /></>}
        {inp.text_excerpt && <><h5>Text sent to the model</h5><pre className="excerpt">{inp.text_excerpt}</pre></>}
        {!d.thumbnail && !inp.text_excerpt && <p className="small muted">Only the name and details above (no content could be read).</p>}
      </div>
      <details className="raw">
        <summary>Exact prompt and raw reply</summary>
        <h5>System prompt</h5><pre>{t.system}</pre>
        <h5>Message{t.image_attached ? ' (+ image above)' : ''}</h5><pre>{t.user}</pre>
        <h5>Raw reply</h5><pre>{t.raw_reply || t.error}</pre>
      </details>
    </div>
  )
}

function buildTree(paths) {
  const root = { children: {}, count: 0 }
  for (const [p, n] of paths) {
    let node = root
    node.count += n
    for (const seg of p ? p.split('/') : []) {
      node = node.children[seg] ||= { children: {}, count: 0 }
      node.count += n
    }
  }
  return root
}

function TreeNode({ name, node, depth }) {
  return (
    <>
      {name && <div className="tnode" style={{ paddingLeft: depth * 18 }}>📁 {name} <span className="muted">({node.count})</span></div>}
      {Object.entries(node.children).sort().map(([k, v]) => <TreeNode key={k} name={k} node={v} depth={depth + 1} />)}
    </>
  )
}

function TreeCard({ scan, items }) {
  const live = items.filter((s) => s.status !== 'error' && s.status !== 'rejected')
  const counts = {}
  for (const s of live) counts[s.folder] = (counts[s.folder] || 0) + 1
  const tree = buildTree(Object.entries(counts))
  const changes = Object.entries(scan.tree?.mapping || {}).filter(([a, b]) => a !== b)
  return (
    <section className="card">
      <h2>2. Suggested folder tree</h2>
      <div className="why">
        <div className="col tree">
          <div className="tnode">📁 {scan.root.split('/').pop()} <span className="muted">({tree.count})</span></div>
          <TreeNode node={tree} depth={0} />
        </div>
        <div className="col">
          <h4>How this tree was made</h4>
          <p className="small">The model first suggested a folder for each file on its own. {scan.tree ? 'Then it was asked to merge near-duplicate folders.' : scan.status === 'running' ? 'The tidy-up runs when the scan finishes.' : ''}</p>
          {scan.tree?.reason && <p>{scan.tree.reason}</p>}
          {changes.length > 0 && (
            <ul>{changes.map(([a, b]) => <li key={a}><code>{a}</code> → <code>{b}</code> ({scan.tree.before[a]} {scan.tree.before[a] === 1 ? 'file' : 'files'})</li>)}</ul>
          )}
          {scan.tree && !changes.length && <p className="small muted">No folders were merged.</p>}
          {scan.tree?.transcript && (
            <details className="raw"><summary>Exact prompt and raw reply</summary>
              <pre>{scan.tree.transcript.user}</pre><pre>{scan.tree.transcript.raw_reply || scan.tree.transcript.error}</pre>
            </details>
          )}
        </div>
      </div>
    </section>
  )
}

function ApplyModal({ preview, onApply, onClose, goHistory }) {
  const done = preview.done
  return (
    <div className="modal-bg" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <h2>{done ? 'Changes applied' : `Apply ${preview.ops.length} changes?`}</h2>
        {!done && <p className="small">These are the exact moves that will happen. Existing files are never overwritten. You can undo the whole batch from History.</p>}
        {done && preview.batch && <p>Batch #{preview.batch.id}: {preview.batch.ops.filter((o) => o.status === 'done').length} done, {preview.batch.ops.filter((o) => o.status === 'failed').length} failed.</p>}
        <table className="ops">
          <thead><tr><th>From</th><th>To</th><th>Note</th>{done && <th>Result</th>}</tr></thead>
          <tbody>
            {preview.ops.map((o, i) => {
              const res = done && preview.batch?.ops[i]
              return (
                <tr key={i}><td className="path">{o.from}</td><td className="path">{o.to}</td><td className="small">{o.note}</td>
                  {done && <td className={res?.status === 'done' ? 'ok' : 'err'}>{res?.status}{res?.error ? `: ${res.error}` : ''}</td>}</tr>
              )
            })}
          </tbody>
        </table>
        {preview.skipped.length > 0 && <><h5>Skipped</h5><ul className="small">{preview.skipped.map((s) => <li key={s.id}>#{s.id}: {s.reason}</li>)}</ul></>}
        <div className="row end">
          <button onClick={onClose}>{done ? 'Close' : 'Cancel'}</button>
          {done ? <button className="primary" onClick={goHistory}>See history</button>
            : <button className="primary" disabled={!preview.ops.length} onClick={onApply}>Apply {preview.ops.length} changes</button>}
        </div>
      </div>
    </div>
  )
}

function History({ setError }) {
  const [batches, setBatches] = useState([])
  const [confirm, setConfirm] = useState(null)
  const load = () => api.batches().then(setBatches).catch((e) => setError(e.message))
  useEffect(() => { load() }, [])
  const undo = async (id) => {
    try {
      const r = await api.undo(id)
      if (r.failed.length) setError(`Undo restored ${r.undone} files; ${r.failed.length} could not be restored: ${r.failed.map((f) => f.error).join('; ')}`)
    } catch (e) { setError(e.message) }
    setConfirm(null)
    load()
  }
  return (
    <section className="card">
      <h2>Change history</h2>
      <p className="small muted">Every change is also written to <code>/config/changes.log.jsonl</code>.</p>
      {!batches.length && <p className="muted">No changes applied yet.</p>}
      {batches.map((b) => (
        <div key={b.id} className="batch">
          <div className="row">
            <strong>Batch #{b.id}</strong>
            <span className="muted">{b.root} · {fmtTime(b.applied_at)} · {b.ops.length} changes</span>
            {b.undone_at ? <span className="tag">undone {fmtTime(b.undone_at)}</span>
              : confirm === b.id ? (<><span>Undo all {b.ops.filter((o) => o.status === 'done' || o.status === 'undo_failed').length} moves?</span>
                <button className="primary" onClick={() => undo(b.id)}>Yes, undo</button><button onClick={() => setConfirm(null)}>No</button></>)
              : <button onClick={() => setConfirm(b.id)}>Undo batch</button>}
          </div>
          <details>
            <summary>Show changes</summary>
            <table className="ops">
              <thead><tr><th>From</th><th>To</th><th>Status</th><th>Note</th></tr></thead>
              <tbody>{b.ops.map((o) => (
                <tr key={o.id}><td className="path">{o.src.replace(b.root + '/', '')}</td><td className="path">{o.dst.replace(b.root + '/', '')}</td>
                  <td>{o.status}{o.error ? `: ${o.error}` : ''}</td><td className="small">{o.note}</td></tr>
              ))}</tbody>
            </table>
          </details>
        </div>
      ))}
    </section>
  )
}
