import React, { useEffect, useState } from 'react'
import { api } from './api.js'
import { Status } from './App.jsx'

const FIELDS = [
  ['invoice_number', 'Invoice number'], ['invoice_date', 'Invoice date'], ['supplier_name', 'Supplier'],
  ['customer_name', 'Customer'], ['subtotal', 'Subtotal'], ['tax', 'Tax'], ['total', 'Total'], ['currency', 'Currency'],
]
const NUMERIC = new Set(['subtotal', 'tax', 'total'])

function Conf({ v }) {
  if (v == null) return null
  const cls = v >= 0.9 ? 'hi' : v >= 0.6 ? 'mid' : 'lo'
  return <span className={`conf conf-${cls}`} title="extraction confidence">{Math.round(v * 100)}%</span>
}

function InvoiceEditor({ inv, onSaved }) {
  const [form, setForm] = useState(null)
  const [items, setItems] = useState([])
  const [touched, setTouched] = useState(new Set())
  const [itemsTouched, setItemsTouched] = useState(false)
  const [saving, setSaving] = useState(false)
  const [err, setErr] = useState('')
  useEffect(() => {
    setForm(Object.fromEntries(FIELDS.map(([k]) => [k, k === 'invoice_number' && typeof inv.data[k] === 'string'
      ? inv.data[k].trim() : inv.data[k] ?? ''])))
    setItems((inv.data.line_items || []).map((i) => ({ ...i })))
    setTouched(new Set())
    setItemsTouched(false)
    setErr('')
  }, [inv.id])
  if (!form) return null
  const issuesFor = (k) => inv.issues.filter((i) => i.field === k || i.field?.startsWith(k + '['))
  const save = async (markReviewed) => {
    setSaving(true); setErr('')
    const body = { mark_reviewed: markReviewed }
    for (const [k] of FIELDS) {
      const v = form[k] === '' ? null : NUMERIC.has(k) ? Number(form[k]) : form[k]
      if (touched.has(k)) body[k] = v
    }
    const cleanItems = items.map((i) => ({
      description: i.description || null,
      quantity: i.quantity === '' || i.quantity == null ? null : Number(i.quantity),
      unit_price: i.unit_price === '' || i.unit_price == null ? null : Number(i.unit_price),
      amount: i.amount === '' || i.amount == null ? null : Number(i.amount),
    }))
    if (itemsTouched || JSON.stringify(cleanItems) !== JSON.stringify(inv.data.line_items || [])) body.line_items = cleanItems
    try {
      const updated = await api.correct(inv.id, body)
      setForm(Object.fromEntries(FIELDS.map(([k]) => [k, k === 'invoice_number' && typeof updated.data[k] === 'string'
        ? updated.data[k].trim() : updated.data[k] ?? ''])))
      setItems((updated.data.line_items || []).map((i) => ({ ...i })))
      setTouched(new Set())
      setItemsTouched(false)
      onSaved(updated)
      if (markReviewed) {
        const accepted = updated.issues.filter((i) => i.severity === 'error')
        if (accepted.length) {
          setErr(`Marked reviewed with ${accepted.length} validation error(s) still present. See the issues above.`)
        }
      }
    } catch (e) { setErr(e.message) }
    setSaving(false)
  }
  const markReviewed = () => {
    const errors = inv.issues.filter((i) => i.severity === 'error')
    if (errors.length && !window.confirm(
      `This invoice has ${errors.length} validation error(s). Mark it reviewed anyway?\n\n${errors.map((i) => i.message).join('\n')}`
    )) return
    save(true)
  }
  const setField = (k, v) => {
    setForm({ ...form, [k]: v })
    setTouched((prev) => new Set(prev).add(k))
  }
  const setItem = (i, k, v) => {
    setItems(items.map((it, j) => (j === i ? { ...it, [k]: v } : it)))
    setItemsTouched(true)
  }
  const errors = inv.issues.filter((i) => i.severity === 'error')
  const warnings = inv.issues.filter((i) => i.severity !== 'error')
  return (
    <div className="editor">
      <div className="editor-head">
        <h3>Invoice {inv.invoice_number ?? <i>(no number)</i>}</h3>
        <Status s={inv.review_status} />
        <span className="muted small">{inv.source_ref} · extractor: {inv.extractor}</span>
      </div>
      {(errors.length > 0 || warnings.length > 0) && (
        <ul className="issues">
          {errors.map((i, k) => <li key={'e' + k} className="err">✖ {i.message}</li>)}
          {warnings.map((i, k) => <li key={'w' + k} className="warn">▲ {i.message}</li>)}
        </ul>
      )}
      <div className="fields">
        {FIELDS.map(([k, label]) => (
          <label key={k} className={issuesFor(k).some((i) => i.severity === 'error') ? 'bad' : ''}>
            <span>{label} <Conf v={touched.has(k) ? 1 : inv.confidence[k]} /></span>
            {touched.has(k) && <span className="manual-edit" role="status">Manually edited; 100% confidence after save.</span>}
            <input value={form[k]} type={NUMERIC.has(k) ? 'number' : k === 'invoice_date' ? 'date' : 'text'}
              step="0.01" onChange={(e) => setField(k, e.target.value)}
              placeholder={inv.data[k] == null ? 'not found' : ''} />
          </label>
        ))}
      </div>
      <h4>Line items <Conf v={itemsTouched ? 1 : inv.confidence.line_items} />
        {itemsTouched && <span className="manual-edit">Manually edited; 100% confidence after save.</span>}</h4>
      <table className="grid items">
        <thead><tr><th>Description</th><th className="num">Qty</th><th className="num">Unit price</th>
          <th className="num">Amount</th><th /></tr></thead>
        <tbody>
          {items.map((it, i) => {
            const bad = inv.issues.some((x) => x.field?.startsWith(`line_items[${i + 1}]`) && x.severity === 'error')
            return (
              <tr key={i} className={bad ? 'badrow' : ''}>
                <td><input value={it.description ?? ''} onChange={(e) => setItem(i, 'description', e.target.value)} /></td>
                {['quantity', 'unit_price', 'amount'].map((k) => (
                  <td key={k}><input className="num" type="number" step="0.01" value={it[k] ?? ''}
                    onChange={(e) => setItem(i, k, e.target.value)} /></td>))}
                <td><button className="ghost" onClick={() => setItems(items.filter((_, j) => j !== i))}>✕</button></td>
              </tr>
            )
          })}
          {!items.length && <tr><td colSpan={5} className="muted center">No line items</td></tr>}
        </tbody>
      </table>
      <button className="ghost" onClick={() => {
        setItems([...items, { description: '', quantity: '', unit_price: '', amount: '' }])
        setItemsTouched(true)
      }}>+ Add line</button>
      {err && <div className="notice">{err}</div>}
      <div className="actions">
        <button disabled={saving} onClick={() => save(false)}>Save corrections</button>
        <button disabled={saving} className="secondary" onClick={markReviewed}
          title="Mark this invoice reviewed, including any errors you explicitly accept">Save &amp; mark reviewed</button>
      </div>
    </div>
  )
}

export default function DocumentView({ id, focus, back }) {
  const [doc, setDoc] = useState(null)
  const [sel, setSel] = useState(focus)
  const [pages, setPages] = useState(null)
  const [tab, setTab] = useState('data')
  const load = () => api.document(id).then((d) => {
    setDoc(d)
    if (!sel && d.invoices.length) setSel(d.invoices[0].id)
  })
  useEffect(() => {
    load()
    const t = setInterval(() => { if (doc?.status === 'done' || doc?.status === 'failed') return; load() }, 1500)
    return () => clearInterval(t)
  }, [id, doc?.status])  // eslint-disable-line
  useEffect(() => { if (tab === 'text' && !pages) api.pages(id).then(setPages) }, [tab])  // eslint-disable-line
  if (!doc) return <p>Loading…</p>
  const inv = doc.invoices.find((i) => i.id === sel)
  return (
    <div>
      <div className="toolbar">
        <button className="ghost" onClick={back}>← Back</button>
        <h2 className="fname">{doc.filename}</h2>
        <Status s={doc.status} />
        <span className="muted small">{doc.file_type} · {doc.page_count ?? '?'} pages ·
          {doc.processing_ms != null ? ` ${(doc.processing_ms / 1000).toFixed(2)} s` : ''} · attempts {doc.attempts}</span>
        <a href={api.fileUrl(id)} target="_blank" rel="noreferrer">Original file</a>
        <button className="secondary" onClick={() => api.reprocess(id).then(load)}>Reprocess</button>
      </div>
      {doc.status !== 'done' && (
        <div className="panel">
          <div className="bar big"><div style={{ width: `${Math.round(doc.progress * 100)}%` }} /></div>
          <p>{doc.stage}</p>
          {doc.error && <p className="err">{doc.error}</p>}
        </div>
      )}
      <div className="subtabs">
        {[['data', `Extracted invoices (${doc.invoices.length})`], ['text', 'Extracted text'], ['history', 'History']].map(([k, l]) => (
          <button key={k} className={tab === k ? 'active' : ''} onClick={() => setTab(k)}>{l}</button>))}
      </div>
      {tab === 'data' && (
        <div className="split">
          <ul className="invlist">
            {doc.invoices.map((i) => (
              <li key={i.id} className={i.id === sel ? 'sel' : ''} onClick={() => setSel(i.id)}>
                <b>{i.invoice_number ?? '(no number)'}</b> <Status s={i.review_status} />
                <div className="small muted">{i.supplier_name ?? '-'} · {i.total ?? '-'} {i.currency ?? ''}</div>
                <div className="small muted">{i.source_ref}</div>
              </li>
            ))}
            {!doc.invoices.length && <li className="muted">No invoices extracted</li>}
          </ul>
          {inv ? <InvoiceEditor inv={inv} onSaved={(n) => setDoc({
            ...doc, invoices: doc.invoices.map((x) => (x.id === n.id ? n : x)),
          })} /> : <div />}
        </div>
      )}
      {tab === 'text' && (
        <div>
          {pages?.map((p) => (
            <div key={p.page_no} className="page">
              <div className="small muted">{p.label ? `sheet ${p.label}` : `page ${p.page_no}`} · {p.method}
                {p.ocr_confidence != null && ` · OCR confidence ${(p.ocr_confidence * 100).toFixed(0)}%`}</div>
              <pre>{p.text || '(empty)'}</pre>
            </div>
          ))}
          {pages?.length === 20 && <p className="muted">First 20 pages shown (use the API for more).</p>}
        </div>
      )}
      {tab === 'history' && (
        <table className="grid">
          <thead><tr><th>Time</th><th>Event</th><th>Detail</th></tr></thead>
          <tbody>{doc.history.map((h, i) => (
            <tr key={i}><td className="small">{new Date(h.ts * 1000).toLocaleString()}</td><td>{h.event}</td>
              <td className="small mono">{h.detail ? JSON.stringify(h.detail) : ''}</td></tr>))}</tbody>
        </table>
      )}
    </div>
  )
}
