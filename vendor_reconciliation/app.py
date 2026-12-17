"""Vendor account reconciliation, mounted inside the RS Infotech portal.

The portal owns login and sessions: it passes the signed-in user, the shared
database engine and the table prefix in the WSGI environ (portal.user,
portal.engine, portal.db_prefix). All data belongs to portal.user's company_id.

Run outside the portal for development:  python dev_server.py
"""
import os
import secrets
from datetime import datetime
from urllib.parse import urlparse

from flask import Flask, Response, g, jsonify, request
from markupsafe import escape
from werkzeug.utils import secure_filename

from . import db

DIST = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'frontend', 'dist'))
PAGE_SIZE = 25
ALLOWED = {'.xlsx', '.xlsm', '.csv', '.txt', '.pdf'}
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'

app = Flask(__name__, static_folder=DIST, static_url_path='')
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024

NO_COMPANY_PAGE = ('<!doctype html><meta charset="utf-8"><title>Vendor Reconciliation</title>'
                   '<p>Vendor Reconciliation is available to client company accounts only.</p>'
                   '<p><a href="/apps">Back to my apps</a></p>')


# ---------- portal gate / CSRF ----------

def _origin_ok():
    origin = request.headers.get('Origin') or request.headers.get('Referer')
    if not origin:
        return True  # non-browser clients; the custom header still gates
    return urlparse(origin).netloc == request.host


@app.before_request
def portal_gate():
    user = request.environ.get('portal.user')
    if not user:
        return 'This app only runs inside the portal.', 500
    if user.get('company_id') is None:
        return NO_COMPANY_PAGE, 403
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest' or not _origin_ok():
            return jsonify({'error': 'forbidden'}), 403
    g.user = user
    g.store = db.Store(request.environ['portal.engine'], request.environ['portal.db_prefix'],
                       user['company_id'])


# ---------- pages ----------

@app.route('/')
@app.route('/index.html')
def index():
    # The portal serves /vendor-reconciliation and /vendor-reconciliation/ alike, so pin the
    # base for the page's relative URLs.
    with open(os.path.join(DIST, 'index.html'), encoding='utf-8') as f:
        page = f.read()
    return page.replace('<head>', '<head><base href="%s/">' % escape(request.script_root), 1)


@app.get('/api/me')
def me():
    return jsonify({'logged_in': True, 'username': g.user['username']})


# ---------- reconciliation ----------

def _display_rows(data):
    def when(value):
        return value.isoformat() if hasattr(value, 'isoformat') else (str(value) if value else '')
    rows = []
    for item in data['matched']:
        diff = float(item.get('difference') or 0)
        rows.append({
            'date': when(item.get('date')), 'reference': item.get('reference', ''),
            'particulars': item.get('particulars', ''), 'account_amount': item.get('account_amount', 0),
            'vendor_amount': item.get('vendor_amount', 0), 'difference': diff,
            'status': 'Amount Difference' if abs(diff) > 0.009 else 'Matched',
            'category': 'D' if abs(diff) > 0.009 else '-'})
    for item in data['unmatched_account']:
        rows.append({'date': when(item.get('date')), 'reference': item.get('reference', ''),
                     'particulars': item.get('particulars', ''), 'account_amount': item.get('amount', 0),
                     'vendor_amount': None, 'difference': None, 'status': 'Company Ledger Only',
                     'category': 'A/B/E'})
    for item in data['unmatched_vendor']:
        rows.append({'date': when(item.get('date')), 'reference': item.get('reference', ''),
                     'particulars': item.get('particulars', ''), 'account_amount': None,
                     'vendor_amount': item.get('amount', 0), 'difference': None,
                     'status': 'Vendor Statement Only', 'category': 'B/C'})
    rows.sort(key=lambda row: row.get('date') or '', reverse=True)
    return rows


@app.post('/api/reconcile')
def reconcile():
    from . import reconciliation  # imported here: openpyxl is only needed for this route
    account = request.files.get('account_file')
    vendor = request.files.get('vendor_file')
    has_vendor_file = bool(vendor and vendor.filename)
    vendor_text = request.form.get('vendor_text', '').strip()
    cutoff = request.form.get('cutoff_date', '').strip()
    if not account or not account.filename:
        return jsonify({'error': 'Please upload the Company / Account Ledger.'}), 400
    if not has_vendor_file and not vendor_text:
        return jsonify({'error': 'Please upload the Vendor Statement or paste its text.'}), 400
    try:
        for f in [account, vendor] if has_vendor_file else [account]:
            ext = os.path.splitext(secure_filename(f.filename))[1].lower()
            if ext not in ALLOWED:
                raise ValueError(f'Unsupported file type: {ext}')
        account_name = secure_filename(account.filename)
        vendor_name = secure_filename(vendor.filename) if has_vendor_file else 'Pasted vendor statement.txt'
        data = reconciliation.reconcile_files(account.read(), account_name,
                                              vendor.read() if has_vendor_file else None,
                                              vendor_name, vendor_text, cutoff)
        report = reconciliation.make_report(data).getvalue()
    except Exception as e:
        app.logger.exception('could not process statements')
        return jsonify({'error': f'Could not process statements: {e}'}), 400
    token = secrets.token_urlsafe(18)
    record = {
        'date': datetime.now().strftime('%d %b %Y, %I:%M %p'),
        'account_name': account_name, 'vendor_name': vendor_name,
        'account_count': len(data['account']), 'vendor_count': len(data['vendor']),
        'matched_count': len(data['matched']), 'unmatched_account': len(data['unmatched_account']),
        'unmatched_vendor': len(data['unmatched_vendor']), 'differences': len(data['differences']),
        'categories': {k: len(v) for k, v in data['categories'].items()}}
    g.store.add(token, record, _display_rows(data), report)
    return jsonify({'ok': True, 'result': dict(record, id=token), 'history': g.store.list()})


@app.get('/api/results/<token>')
def results(token):
    """One page of a reconciliation's output rows, filtered like the dashboard filters."""
    record, rows = g.store.record(token), g.store.rows(token)
    if record is None:
        return jsonify({'error': 'Reconciliation not found.'}), 404
    q = request.args.get('q', '').strip().lower()
    date_from, date_to = request.args.get('from', ''), request.args.get('to', '')

    def keep(row):
        text = ' '.join((row.get('reference') or '', row.get('particulars') or '', record['vendor_name'],
                         record['account_name'], row.get('status') or '')).lower()
        d = row.get('date') or ''
        return q in text and (not date_from or (d and d >= date_from)) and (not date_to or (d and d <= date_to))
    matched = [r for r in rows if keep(r)]
    pages = max(1, (len(matched) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(request.args.get('page', 1, type=int), 1), pages)
    return jsonify({'rows': matched[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], 'matched': len(matched),
                    'total': len(rows), 'page': page, 'pages': pages})


@app.get('/api/history')
def history():
    return jsonify({'history': g.store.list()})


@app.delete('/api/history/<token>')
def delete_history_item(token):
    if not g.store.delete(token):
        return jsonify({'error': 'History record not found.'}), 404
    return jsonify({'ok': True, 'history': g.store.list()})


@app.delete('/api/history')
def clear_history():
    g.store.clear()
    return jsonify({'ok': True, 'history': []})


@app.get('/api/download/<token>')
def download(token):
    content = g.store.report(token)
    if not content:
        return jsonify({'error': 'Report not found. Run reconciliation again.'}), 404
    # Plain Response, not send_file: the portal host's wsgi.file_wrapper cannot stream an in-memory buffer.
    return Response(content, mimetype=XLSX,
                    headers={'Content-Disposition': 'attachment; filename="Account_Reconciliation_Report.xlsx"'})


@app.errorhandler(413)
def too_large(_e):
    return jsonify({'error': 'File too large (8 MB max).'}), 413
