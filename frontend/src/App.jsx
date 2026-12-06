import React, { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api.js'
import DocumentView from './DocumentView.jsx'

const fmtSize = (b) => (b > 1e6 ? (b / 1e6).toFixed(1) + ' MB' : Math.max(1, Math.round(b / 1e3)) + ' KB')
const fmtMoney = (v, c) => (v == null ? '-' : Number(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + (c ? ' ' + c : ''))
export { fmtMoney }

export function Status({ s }) {
  return <span className={`chip chip-${s}`}>{s?.replace('_', ' ')}</span>
}

function Upload({ onUploaded }) {
  const [drag, setDrag] = useState(false)
  const [busy, setBusy] = useState(false)
  const [msgs, setMsgs] = useState([])
  const input = useRef()
  const send = async (files) => {
    if (!files.length) return
    setBusy(true)
    try {
      const r = await api.upload(files)
      setMsgs(r.documents.filter((d) => !d.accepted || d.duplicate_file_of).map((d) =>
        d.accepted ? `${d.filename}: identical file already uploaded as "${d.duplicate_file_of.filename}"`
          : `${d.filename}: rejected (${d.error})`))
      onUploaded()
    } catch (e) { setMsgs([e.message]) }
    setBusy(false)
  }
  return (
    <div>
      <div className={`drop ${drag ? 'drag' : ''}`}
        onDragOver={(e) => { e.preventDefault(); setDrag(true) }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); send([...e.dataTransfer.files]) }}
        onClick={() => input.current.click()}>
        <input ref={input} type="file" multiple hidden
          accept=".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv"
          onChange={(e) => { send([...e.target.files]); e.target.value = '' }} />
        <strong>{busy ? 'Uploading…' : 'Drop files here or click to choose'}</strong>
        <span>PDF, JPG, PNG, TIFF, XLSX, XLS, CSV. Several files at once.</span>
      </div>
      {msgs.map((m, i) => <div key={i} className="notice">{m}</div>)}
    </div>
  )
}

function Documents({ open }) {
  const [docs, setDocs] = useState([])
  const [filter, setFilter] = useState('')
  const load = useCallback(() => api.documents().then(setDocs).catch(() => {}), [])
  useEffect(() => {
    load()
    const t = setInterval(load, 1500)        // live progress
    return () => clearInterval(t)
  }, [load])
  const shown = filter ? docs.filter((d) => d.status === filter) : docs
  const failed = docs.filter((d) => d.status === 'failed').length
  return (
    <>
      <Upload onUploaded={load} />
      <div className="toolbar">
        <h2>Documents</h2>
        <select value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="">All statuses</option>
          {['queued', 'processing', 'done', 'failed'].map((s) => <option key={s}>{s}</option>)}
        </select>
        {failed > 0 && <button onClick={() => api.reprocessFailed().then(load)}>Retry {failed} failed</button>}
      </div>
      <table className="grid">
        <thead><tr><th>File</th><th>Type</th><th>Size</th><th>Status</th><th>Progress</th><th>Pages</th>
          <th>Invoices</th><th>Needs review</th><th>Time</th></tr></thead>
        <tbody>
          {shown.map((d) => (
            <tr key={d.id} onClick={() => open(d.id)} className="clickable">
              <td className="fname" title={d.filename}>{d.filename}</td>
              <td>{d.file_type}</td>
              <td>{fmtSize(d.size_bytes)}</td>
              <td><Status s={d.status} />{d.error && <div className="err small" title={d.error}>{d.error.slice(0, 60)}</div>}</td>
              <td>
                <div className="bar"><div style={{ width: `${Math.round(d.progress * 100)}%` }} /></div>
                <div className="small muted">{d.stage}</div>
              </td>
              <td>{d.page_count ?? '-'}</td>
              <td>{d.invoice_count}</td>
              <td>{d.review_count > 0 ? <span className="chip chip-needs_review">{d.review_count}</span> : '-'}</td>
              <td>{d.processing_ms != null ? (d.processing_ms / 1000).toFixed(1) + ' s' : '-'}</td>
            </tr>
          ))}
          {!shown.length && <tr><td colSpan={9} className="muted center">No documents yet</td></tr>}
        </tbody>
      </table>
    </>
  )
}

function Results({ rows, open }) {
  return (
    <table className="grid">
      <thead><tr><th>Invoice #</th><th>Date</th><th>Supplier</th><th>Customer</th><th className="num">Total</th>
        <th>Status</th><th>Source</th>{rows.some((r) => r.score) && <th>Score</th>}</tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id} className="clickable" onClick={() => open(r.document_id, r.id)}>
            <td><b>{r.invoice_number ?? <i className="muted">missing</i>}</b>
              {r.snippet && <div className="small muted">{r.snippet}</div>}</td>
            <td>{r.invoice_date ?? '-'}</td>
            <td>{r.supplier_name ?? '-'}</td>
            <td>{r.customer_name ?? '-'}</td>
            <td className="num">{fmtMoney(r.total, r.currency)}</td>
            <td><Status s={r.review_status} /></td>
            <td className="small">{r.filename}<div className="muted">{r.source_ref}</div></td>
            {rows.some((x) => x.score) && <td className="small">{r.score?.toFixed(3)}</td>}
          </tr>
        ))}
        {!rows.length && <tr><td colSpan={8} className="muted center">No results</td></tr>}
      </tbody>
    </table>
  )
}

function Search({ open }) {
  const [p, setP] = useState({ q: '', mode: 'hybrid', supplier: '', review_status: '', currency: '',
    date_from: '', date_to: '', min_total: '', max_total: '', file_type: '' })
  const [res, setRes] = useState(null)
  const [err, setErr] = useState('')
  const run = (e) => {
    e?.preventDefault()
    setErr('')
    api.search(p).then(setRes).catch((x) => setErr(x.message))
  }
  useEffect(() => { run() }, [])  // eslint-disable-line
  const set = (k) => (e) => setP({ ...p, [k]: e.target.value })
  return (
    <>
      <form className="search" onSubmit={run}>
        <input className="q" placeholder='Search text or meaning, e.g. "toner cartridges from Globex" or "freight"'
          value={p.q} onChange={set('q')} />
        <select value={p.mode} onChange={set('mode')}>
          <option value="hybrid">Hybrid</option><option value="keyword">Keyword</option>
          <option value="semantic">Semantic</option>
        </select>
        <button type="submit">Search</button>
        <div className="filters">
          <input placeholder="Supplier" value={p.supplier} onChange={set('supplier')} />
          <select value={p.review_status} onChange={set('review_status')}>
            <option value="">Any status</option><option value="ok">ok</option>
            <option value="needs_review">needs review</option><option value="corrected">corrected</option>
          </select>
          <select value={p.file_type} onChange={set('file_type')}>
            <option value="">Any source</option>
            {['pdf', 'image', 'xlsx', 'xls', 'csv'].map((t) => <option key={t}>{t}</option>)}
          </select>
          <input placeholder="Currency" value={p.currency} onChange={set('currency')} size={6} />
          <label>From <input type="date" value={p.date_from} onChange={set('date_from')} /></label>
          <label>To <input type="date" value={p.date_to} onChange={set('date_to')} /></label>
          <input placeholder="Min total" type="number" value={p.min_total} onChange={set('min_total')} />
          <input placeholder="Max total" type="number" value={p.max_total} onChange={set('max_total')} />
        </div>
      </form>
      {err && <div className="notice">{err}</div>}
      {res && <p className="muted small">{res.results.length} results
        {res.embedding_model && <> · semantic model: {res.embedding_model}</>}</p>}
      {res && <Results rows={res.results} open={open} />}
    </>
  )
}

function Review({ open }) {
  const [rows, setRows] = useState([])
  useEffect(() => { api.search({ review_status: 'needs_review', limit: 500 }).then((r) => setRows(r.results)) }, [])
  return (
    <>
      <h2>Review queue <span className="muted">({rows.length})</span></h2>
      <p className="muted">Invoices with validation errors or low-confidence fields. Open one to correct it.</p>
      <Results rows={rows} open={open} />
    </>
  )
}

function CrossVerify({ open }) {
  const [rows, setRows] = useState(null)
  useEffect(() => { api.reconcile().then(setRows) }, [])
  if (!rows) return <p>Loading…</p>
  return (
    <>
      <h2>Cross-verification</h2>
      <p className="muted">The same invoice number found in more than one document (PDF↔PDF, PDF↔Excel, image↔CSV…),
        compared field by field.</p>
      <table className="grid">
        <thead><tr><th>Invoice #</th><th>Pair</th><th>Result</th><th>Sources</th><th>Differences</th></tr></thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.invoice_number}>
              <td><b>{r.invoice_number}</b></td>
              <td>{r.pair_type}</td>
              <td><span className={`chip ${r.status === 'match' ? 'chip-ok' : 'chip-failed'}`}>{r.status}</span></td>
              <td className="small">{r.sources.map((s) => (
                <div key={s.invoice_id} className="link" onClick={() => open(s.document_id, s.invoice_id)}>
                  {s.filename}: {fmtMoney(s.total)}</div>))}</td>
              <td className="small">{r.differences.length ? r.differences.map((d, i) => (
                <div key={i}><b>{d.field}</b>: {String(d.a)} ≠ {String(d.b)}</div>)) : <span className="muted">none</span>}</td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={5} className="muted center">No invoice appears in more than one document yet</td></tr>}
        </tbody>
      </table>
    </>
  )
}

export default function App() {
  const [tab, setTab] = useState('documents')
  const [doc, setDoc] = useState(null)     // {id, invoice}
  const [stats, setStats] = useState(null)
  useEffect(() => {
    const load = () => api.stats().then(setStats).catch(() => {})
    load()
    const t = setInterval(load, 3000)
    return () => clearInterval(t)
  }, [])
  const open = (id, invoice) => setDoc({ id, invoice })
  const tabs = [['documents', 'Documents'], ['review', 'Review queue'], ['search', 'Search'], ['cross', 'Cross-verify']]
  return (
    <div className="app">
      <header>
        <div className="brand">DocIntel <span>invoice document intelligence</span></div>
        <nav>{tabs.map(([k, l]) => (
          <button key={k} className={tab === k && !doc ? 'active' : ''} onClick={() => { setDoc(null); setTab(k) }}>
            {l}{k === 'review' && stats?.invoices?.needs_review ? <span className="badge">{stats.invoices.needs_review}</span> : null}
          </button>))}
        </nav>
        {stats && <div className="stats small">
          {Object.entries(stats.documents).map(([k, v]) => <span key={k}>{v} {k}</span>)}
          <span>{stats.llm_enabled ? `LLM: ${stats.llm_model}` : 'rule extractor (LLM off)'}</span>
        </div>}
      </header>
      <main>
        {doc ? <DocumentView id={doc.id} focus={doc.invoice} back={() => setDoc(null)} />
          : tab === 'documents' ? <Documents open={open} />
            : tab === 'review' ? <Review open={open} />
              : tab === 'search' ? <Search open={open} />
                : <CrossVerify open={open} />}
      </main>
    </div>
  )
}
