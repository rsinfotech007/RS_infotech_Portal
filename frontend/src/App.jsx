import React, { useEffect, useMemo, useState } from 'react';
import { ArrowDownToLine, BarChart3, CheckCircle2, ClipboardList, FileSpreadsheet, FileUp, History, RefreshCw, Search, ShieldCheck, Trash2, UploadCloud, X } from 'lucide-react';

const API = 'api';
const inr = v => v == null ? '-' : Number(v).toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const XHR = { 'X-Requested-With': 'XMLHttpRequest' };  // the server requires this on every write

export default function App() {
  const [user, setUser] = useState(null), [checking, setChecking] = useState(true);
  const [accountFile, setAccountFile] = useState(null), [vendorFile, setVendorFile] = useState(null), [vendorAccount, setVendorAccount] = useState(''), [asAt, setAsAt] = useState('');
  const [result, setResult] = useState(null), [rowsPage, setRowsPage] = useState(null), [pageNo, setPageNo] = useState(1), [resultSearch, setResultSearch] = useState(''), [dateFrom, setDateFrom] = useState(''), [dateTo, setDateTo] = useState(''), [history, setHistory] = useState([]), [loading, setLoading] = useState(false), [error, setError] = useState(''), [query, setQuery] = useState(''), [historyBusy, setHistoryBusy] = useState(false);

  useEffect(() => {
    fetch(`${API}/me`).then(r => r.json()).then(d => { if (d.logged_in) { setUser(d.username); loadHistory(); } }).catch(() => {}).finally(() => setChecking(false));
  }, []);
  async function loadHistory() {
    try { const r = await fetch(`${API}/history`); if (r.ok) setHistory((await r.json()).history || []); }
    catch { setError('History load nahi ho payi. Backend check karo.'); }
  }
  async function downloadReport(id) {
    try {
      const r = await fetch(`${API}/download/${id}`);
      if (!r.ok) { const d = await r.json().catch(()=>({})); throw new Error(d.error || 'Report download nahi ho paya.'); }
      const blob = await r.blob(), url = URL.createObjectURL(blob), a = document.createElement('a');
      a.href=url; a.download='Account_Reconciliation_Report.xlsx'; document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
    } catch(e) { setError(e.message); }
  }
  async function reconcile(e) {
    e.preventDefault(); setError('');
    if (!accountFile || !vendorFile) { setError('Please provide both the company statement (Excel) and the vendor statement (PDF).'); return; }
    const fd = new FormData(); fd.append('account_file', accountFile); fd.append('vendor_file', vendorFile); fd.append('vendor_account', vendorAccount); fd.append('cutoff_date', asAt);
    setLoading(true);
    try {
      const r = await fetch(`${API}/reconcile`, {method:'POST', body:fd, headers:XHR}), d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Reconciliation failed');
      setResult(d.result); setRowsPage(null); setPageNo(1); setResultSearch(''); setDateFrom(''); setDateTo(''); setHistory(d.history || []);
      window.setTimeout(() => document.getElementById('reconciliation-result')?.scrollIntoView({behavior:'smooth', block:'start'}), 150);
    } catch(e) { setError(e.message.includes('Failed to fetch') ? 'Backend se connection nahi ho raha. Pehle python app.py run karo.' : e.message); }
    finally { setLoading(false); }
  }
  async function deleteHistoryItem(id) {
    if (!window.confirm('Kya aap is particular reconciliation history aur uski Excel report ko delete karna chahte hain?')) return;
    setHistoryBusy(true); setError('');
    try {
      const r = await fetch(`${API}/history/${id}`, {method:'DELETE', headers:XHR}), d = await r.json();
      if (!r.ok) throw new Error(d.error || 'Delete nahi ho paya.');
      setHistory(d.history || []); if (result?.id === id) { setResult(null); setRowsPage(null); }
    } catch(e) { setError(e.message); } finally { setHistoryBusy(false); }
  }
  async function clearHistory() {
    if (!history.length) return;
    if (!window.confirm('Kya aap poori reconciliation history aur sabhi saved Excel reports delete karna chahte hain? Ye action undo nahi hoga.')) return;
    setHistoryBusy(true); setError('');
    try {
      const r = await fetch(`${API}/history`, {method:'DELETE', headers:XHR}), d = await r.json();
      if (!r.ok) throw new Error(d.error || 'History clear nahi ho payi.');
      setHistory([]); setResult(null); setRowsPage(null);
    } catch(e) { setError(e.message); } finally { setHistoryBusy(false); }
  }
  const filteredHistory = useMemo(() => history.filter(h => `${h.account_name} ${h.vendor_name} ${h.date}`.toLowerCase().includes(query.toLowerCase())), [history, query]);
  useEffect(() => {
    if (!result) return;
    const timer = setTimeout(() => {  // the output rows are paged and filtered on the server, 25 per page
      const qs = new URLSearchParams({ q: resultSearch, from: dateFrom, to: dateTo, page: pageNo });
      fetch(`${API}/results/${result.id}?${qs}`).then(r => r.ok ? r.json() : Promise.reject()).then(setRowsPage)
        .catch(() => setError('Output rows load nahi ho paye.'));
    }, 300);
    return () => clearTimeout(timer);
  }, [result?.id, resultSearch, dateFrom, dateTo, pageNo]);
  if (checking) return <div className="loading-screen">Loading AnalyticsTool…</div>;
  if (!user) return <div className="loading-screen">Could not reach the server.</div>;

  return <div className="single-dashboard"><main className="main single-main">
    <header className="topbar"><div><div className="eyebrow">PROCUREMENT & FINANCIAL ANALYTICS</div><h2>Vendor Account Reconciliation Dashboard</h2><p className="topbar-subtitle">Upload · Reconcile · Download · Track history — all in one place</p></div><div className="profile"><div className="avatar">{user.slice(0,1).toUpperCase()}</div><div><b>{user}</b><small>Signed in</small></div><a className="logout-btn" href="/apps" title="Back to my apps">Back to my apps</a></div></header>
    {error && <div className="error-banner"><X size={17}/>{error}<button onClick={()=>setError('')}><X size={16}/></button></div>}
    <div className="welcome single-welcome"><div><div className="eyebrow light">YOUR WORKSPACE</div><h1>Smarter reconciliation.<br/>Clearer financial decisions.</h1><p>Compare company and vendor statements, review differences and keep every report organized.</p></div><BarChart3 size={72} strokeWidth={1.2}/></div>
    <div className="stats-grid"><Stat icon={<FileSpreadsheet/>} label="Total Reconciliations" value={history.length}/><Stat icon={<CheckCircle2/>} label="Matched Transactions" value={history.reduce((n,h)=>n+(h.matched_count||0),0)}/><Stat icon={<ClipboardList/>} label="Unmatched Entries" value={history.reduce((n,h)=>n+(h.unmatched_account||0)+(h.unmatched_vendor||0),0)}/><Stat icon={<History/>} label="Reports Generated" value={history.length}/></div>
    <form className="panel upload-panel" onSubmit={reconcile} id="upload-section"><div className="panel-head"><div><h3><span className="step">01</span> Upload Statements</h3><p>Select your Account statement and vendor statement.</p></div><span className="file-type">XLSX · PDF</span></div><div className="upload-grid"><UploadBox title="Account statement" subtitle="Company account statement (Excel)" accept=".xlsx,.xlsm" file={accountFile} onChange={setAccountFile}/><UploadBox title="Vendor Statement" subtitle="Ledger from the vendor (PDF named by account number)" accept=".pdf" file={vendorFile} onChange={setVendorFile}/></div><div className="output-filters"><label>Vendor account number (default: the PDF file name)<input value={vendorAccount} onChange={e=>setVendorAccount(e.target.value)} placeholder="e.g. 00000027"/></label><label>Company books as at (default: vendor ledger end date)<input type="date" value={asAt} onChange={e=>setAsAt(e.target.value)}/></label></div><div className="form-footer"><div className="hint"><ShieldCheck size={16}/> Files are processed by your reconciliation server.</div><button className="primary" disabled={loading}>{loading?<><RefreshCw className="spin" size={17}/> Reconciling…</>:<><RefreshCw size={17}/> Reconcile Statements</>}</button></div></form>
    {result && <section className="panel result-panel" id="reconciliation-result"><div className="panel-head"><div><h3><span className="step green">02</span> Reconciliation Output</h3><p>Completed for {result.account_name} and {result.vendor_name}</p></div><button className="download-btn" onClick={()=>downloadReport(result.id)}><ArrowDownToLine size={17}/> Download Excel</button></div><div className="result-stats"><Stat label="Company Ledger Entries" value={result.account_count}/><Stat label="Vendor Entries" value={result.vendor_count}/><Stat label="Matched References" value={result.matched_count}/><Stat label="Amount Differences" value={result.differences}/></div><div className="result-stats"><Stat label="Vendor ledger balance" value={inr(result.balances?.vendor)}/><Stat label="Company books balance" value={inr(result.balances?.company)}/><Stat label="Control check (must be 0.00)" value={inr(result.balances?.control)}/></div>{Math.abs(result.balances?.control || 0) > 0.005 && <div className="error-banner">The control check is not zero - review both statements before relying on this report.</div>}<div className="category-title">Category-wise reconciliation summary</div><div className="category-grid">{['A','B','C','D','E'].map((c,i)=><div className="category-card" key={c}><div className={`category-letter cat-${c}`}>{c}</div><div><b>{['Payments in company, not in vendor','Notes not matched','Invoices not matched','Amount Differences','Additional items'][i]}</b><strong>{result.categories?.[c] ?? 0}</strong><small>entries</small></div></div>)}</div><div className="success-note"><CheckCircle2 size={17}/> Reconciliation complete. Excel report is ready; click Download Excel whenever you need it.</div><div className="download-strip"><div><b>Excel report is ready</b><small>Reconciliation and Audit Trail sheets</small></div><button className="download-btn" onClick={()=>downloadReport(result.id)}><ArrowDownToLine size={17}/> Download Excel</button></div><div className="output-records"><div className="output-heading"><div><h4>Transaction-wise Output</h4><p>Search by vendor / customer / particulars and filter by transaction date.</p></div><span>{rowsPage?.matched ?? 0} of {rowsPage?.total ?? 0} records</span></div><div className="output-filters"><div className="search-box"><Search size={17}/><input placeholder="Search vendor, customer, reference or particulars…" value={resultSearch} onChange={e=>{setResultSearch(e.target.value);setPageNo(1)}}/></div><label>From date<input type="date" value={dateFrom} onChange={e=>{setDateFrom(e.target.value);setPageNo(1)}}/></label><label>To date<input type="date" value={dateTo} onChange={e=>{setDateTo(e.target.value);setPageNo(1)}}/></label><button className="outline" onClick={()=>{setResultSearch('');setDateFrom('');setDateTo('');setPageNo(1)}}>Clear filters</button></div><div className="table-wrap"><table className="output-table"><thead><tr><th>DATE</th><th>REFERENCE</th><th>PARTICULARS / VENDOR DETAILS</th><th>COMPANY AMOUNT</th><th>VENDOR AMOUNT</th><th>DIFFERENCE</th><th>STATUS</th><th>CATEGORY</th></tr></thead><tbody>{(rowsPage?.rows || []).map((row,i)=><tr key={`${row.reference}-${i}`}><td>{row.date || '—'}</td><td>{row.reference || '—'}</td><td className="particular-cell">{row.particulars || '—'}</td><td>{row.account_amount == null ? '—' : Number(row.account_amount).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2})}</td><td>{row.vendor_amount == null ? '—' : Number(row.vendor_amount).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2})}</td><td>{row.difference == null ? '—' : Number(row.difference).toLocaleString('en-IN',{minimumFractionDigits:2,maximumFractionDigits:2})}</td><td><span className={row.status==='Matched'?'number-green':'status-review'}>{row.status}</span></td><td>{row.category}</td></tr>)}</tbody></table>{rowsPage && !rowsPage.rows.length && <div className="empty"><Search size={22}/><b>No matching transactions</b><span>Search terms or date filters change karke dekhein.</span></div>}</div>{rowsPage && rowsPage.pages > 1 && <div className="pager"><button className="outline" disabled={rowsPage.page <= 1} onClick={()=>setPageNo(rowsPage.page - 1)}>Previous</button><span>Page {rowsPage.page} of {rowsPage.pages}</span><button className="outline" disabled={rowsPage.page >= rowsPage.pages} onClick={()=>setPageNo(rowsPage.page + 1)}>Next</button></div>}</div></section>}
    <section className="panel history-panel" id="history-section"><div className="panel-head history-heading"><div><h3><span className="step">03</span> Complete Reconciliation History</h3><p>Search, download or delete individual reports. History stays below your results.</p></div><button className="danger-outline" disabled={!history.length || historyBusy} onClick={clearHistory}><Trash2 size={15}/> Delete All History</button></div><div className="history-tools"><div className="search-box"><Search size={17}/><input placeholder="Search vendor or file name…" value={query} onChange={e=>setQuery(e.target.value)}/></div><span>{filteredHistory.length} of {history.length} records</span><button className="outline" onClick={loadHistory}><RefreshCw size={15}/> Refresh</button></div><HistoryTable items={filteredHistory} onDownload={downloadReport} onDelete={deleteHistoryItem} busy={historyBusy}/></section>
    <footer>© 2026 AnalyticsTool <span>PROCUREMENT & FINANCIAL ANALYTICS</span></footer>
  </main></div>;
}
function Stat({icon,label,value}) { return <div className="stat-card">{icon&&<div className="stat-icon">{icon}</div>}<div><small>{label}</small><strong>{value ?? 0}</strong></div></div>; }
function UploadBox({title,subtitle,file,onChange,accept}) { return <label className="upload-box"><input type="file" accept={accept} onChange={e=>onChange(e.target.files?.[0]||null)}/><div className="upload-icon"><UploadCloud size={23}/></div><b>{title}</b><p>{subtitle}</p><span className="choose-file"><FileUp size={15}/>{file?file.name:'Browse files'}</span></label>; }
function HistoryTable({items,onDownload,onDelete,busy}) {
  if(!items?.length) return <div className="empty"><History size={25}/><b>No reconciliation history yet</b><span>Completed reports will appear here.</span></div>;
  return <div className="table-wrap"><table><thead><tr><th>DATE</th><th>COMPANY LEDGER</th><th>VENDOR STATEMENT</th><th>MATCHED</th><th>UNMATCHED</th><th>REPORT</th><th>DELETE</th></tr></thead><tbody>{items.map(h=><tr key={h.id}><td>{h.date}</td><td>{h.account_name}</td><td>{h.vendor_name}</td><td><span className="number-green">{h.matched_count}</span></td><td>{(h.unmatched_account||0)+(h.unmatched_vendor||0)}</td><td><button className="table-download" onClick={()=>onDownload(h.id)}><ArrowDownToLine size={15}/> Excel</button></td><td><button className="delete-row-btn" disabled={busy} onClick={()=>onDelete(h.id)} title="Delete this history"><Trash2 size={15}/></button></td></tr>)}</tbody></table></div>;
}
