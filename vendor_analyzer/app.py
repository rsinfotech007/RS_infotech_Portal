"""Vendor price analysis, mounted inside the RS Infotech portal.

The server owns input validation, Excel parsing, all output calculations and
the Excel/PDF exports. The portal owns login and sessions: it passes the
signed-in user, the shared database engine and the table prefix in the WSGI
environ (portal.user, portal.engine, portal.db_prefix). All data belongs to
portal.user's company_id.

Run outside the portal for development:  python dev_server.py
"""
import io
import os
from urllib.parse import urlparse

from flask import Flask, Response, g, jsonify, request
from markupsafe import escape

from . import db, reports
from .transform import (aggregate, build_multi_xlsx, build_single_xlsx,
                        compute_multi, flat_to_pdata, multi_to_flat_rows,
                        parse_workbook, period_end_key, single_view_rows,
                        validate_record, vendor_aggregate)

FRONTEND = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'frontend'))
PAGE_SIZE = 25

app = Flask(__name__, static_folder=FRONTEND, static_url_path='')
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024

NO_COMPANY_PAGE = ('<!doctype html><meta charset="utf-8"><title>Vendor Analyzer</title>'
                   '<p>Vendor Analyzer is available to client company accounts only.</p>'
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


def _period_order(periods):
    """Periods sorted by their RECORDED date ranges (then declared order)."""
    return sorted(periods, key=lambda p: (period_end_key(p), p.get('n', 0)))


def _stamp_provenance(rec, periods, selection):
    """Stamp a manual record with the period labels+ranges it was entered
    against, so later files can never invent a mapping for it. Baseline =
    the selection's anchor when one is set, else the earliest period by
    recorded date range; comparison = the latest period by date range."""
    ordered = _period_order(periods)
    if not ordered:
        return rec
    cmp_p = ordered[-1]
    base_p = None
    anchor = (selection or {}).get('anchor')
    if anchor:
        base_p = next((p for p in periods if p['id'] == anchor), None)
    if base_p is None and len(ordered) > 1:
        base_p = ordered[0]
    prov = {'cmp_label': cmp_p['label'], 'cmp_range': cmp_p.get('range') or ''}
    if base_p is not None and base_p['id'] != cmp_p['id']:
        prov['base_label'] = base_p['label']
        prov['base_range'] = base_p.get('range') or ''
    rec = dict(rec)
    rec['prov'] = prov
    return rec


def _find_period(periods, label, rng):
    """Match a recorded label against current periods; when both sides carry
    a date range they must agree. No match -> None (never a guess)."""
    if not label:
        return None
    for i, p in enumerate(periods):
        if p['label'] != label:
            continue
        if rng and p.get('range') and p['range'] != rng:
            continue
        return i
    return None


def _record_periods(rec, periods):
    """(baseline index, comparison index) for a manual record, or Nones.
    Stamped records use their stamp. Unstamped records stay unmapped rather
    than inventing a baseline."""
    prov = rec.get('prov')
    if not prov:
        return None, None
    bi = _find_period(periods, prov.get('base_label'), prov.get('base_range') or '')
    ci = _find_period(periods, prov.get('cmp_label'), prov.get('cmp_range') or '')
    return bi, ci


def _manual_as_items(recs, periods):
    """Historic manual records (read-only legacy; no add path) join the
    comparison ONLY through their recorded period provenance. Records whose
    comparison period is not present in the loaded file are left out of the
    math entirely and reported as unmapped; a record with a comparison
    period but no recoverable baseline shows with a no-anchor flag."""
    n = len(periods)
    out = []
    unmapped = 0
    if n == 0:
        return out, len(recs)
    for rec in recs:
        row, err = validate_record(rec)
        if not row:
            continue
        bi, ci = _record_periods(rec, periods)
        if ci is None:
            unmapped += 1
            continue
        pdata = [{'qty': 0, 'unit': row['unit'], 'purchase': 0} for _ in range(n)]
        pdata[ci] = {'qty': row['qty'], 'unit': row['unit'], 'purchase': row['purchase']}
        if row['price1'] and bi is not None and bi != ci:
            # the record's own baseline-period unit price; _carrier marks it as
            # a price carrier ONLY - never a purchase in listings/comparisons
            pdata[bi] = {'qty': 1, 'unit': row['unit'], 'purchase': row['price1'],
                         '_carrier': True}
        out.append({'account': row['account'], 'vendor': row['vendor'] + ' (manual)',
                    'item': row['item'], 'product': row['product'], 'pdata': pdata,
                    '_manual': True})
    return out, unmapped


def _comparison():
    """Shared multi-period comparison state for analysis/export."""
    ds = g.store.load_dataset()
    periods, items = flat_to_pdata(ds)
    sel = (ds.get('selection') if ds else None) or {'years': [], 'anchor': None}
    years = [y for y in sel.get('years', []) if y in {p['id'] for p in periods}]
    anchor = sel.get('anchor') if sel.get('anchor') in {p['id'] for p in periods} else None
    manual, unmapped = _manual_as_items(g.store.load_records(), periods)
    items = items + manual
    if not years:
        return ds, periods, years, anchor, [], {}, [], unmapped, {}, {}
    if len(years) == 1:
        # single-period view: purchase listing only, no comparison at all
        listing = single_view_rows(items, periods, years[0])
        return ds, periods, years, None, listing, {}, [], unmapped, {}, {}
    rows, meta = compute_multi(items, periods, years, anchor)
    cmp_ids = [pid for pid in years if pid != anchor]
    cmp_ids.sort(key=lambda pid: period_end_key(next(p for p in periods if p['id'] == pid)))
    per_year = {pid: aggregate(rows, pid) for pid in cmp_ids}
    # purchase totals for EVERY selected period, anchor included
    idx = {p['id']: i for i, p in enumerate(periods)}
    spend_by_year = {}
    vendor_spend = {}
    for pid in years:
        i = idx[pid]
        total = 0.0
        vs = {}
        for it in items:
            d = it['pdata'][i] if i < len(it.get('pdata') or []) else None
            if d and not d.get('_carrier') and (d.get('qty') or 0) > 0:
                total += d['purchase']
                vs[it['vendor']] = vs.get(it['vendor'], 0.0) + d['purchase']
        spend_by_year[pid] = total
        vendor_spend[pid] = vs
    return ds, periods, years, anchor, rows, per_year, cmp_ids, unmapped, spend_by_year, vendor_spend


def analysis_payload():
    ds, periods, years, anchor, rows, per_year, cmp_ids, unmapped, spend_by_year, vendor_spend = _comparison()
    latest = cmp_ids[-1] if cmp_ids else None  # latest comparison year; anchor can be latest selected, never self-compared
    vendors = {pid: vendor_aggregate(rows, pid) for pid in cmp_ids}
    return {
        'source': ds['source'] if ds else None,
        'periods': [{'id': p['id'], 'label': p['label'], 'range': p['range'],
                     'partial': bool(p.get('partial'))} for p in periods],
        'selection': {'years': years, 'anchor': anchor},
        'view': ('setup' if not years else ('single' if not cmp_ids else 'compare')),
        'cmpYears': cmp_ids,
        'latest': latest,
        'headline': per_year.get(latest) if latest else None,
        'perYear': per_year,
        'vendors': vendors,
        'rows': rows,
        'records': g.store.load_records(),
        'unmappedRecords': unmapped,
        'spendByYear': spend_by_year,
        'vendorSpend': vendor_spend,
    }


def _page(p, flt='all', q='', page=1):
    """One page of the item grid, filtered exactly like the detail export."""
    rows = reports.detail_rows(p, flt, q) if p['view'] == 'compare' else p['rows']
    pages = max(1, (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 1), pages)
    return {'rows': rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE], 'matched': len(rows),
            'total': len(p['rows']), 'page': page, 'pages': pages}


def _summary(p):
    """Everything the dashboard derives from the full row set, so the rows stay here."""
    rows, latest = p['rows'], p['latest']
    out = {'count': len(rows)}
    if p['view'] == 'single':
        vendors = {}
        for r in rows:
            v = vendors.setdefault(r['vendor'], {'name': r['vendor'], 'items': 0, 'spend': 0.0})
            v['items'] += 1
            v['spend'] += r['purchase']
        out['vendors'] = sorted(vendors.values(), key=lambda v: -v['spend'])
        out['spend'] = sum(r['purchase'] for r in rows)
    elif p['view'] == 'compare':
        out.update(spend=0.0, up=0, down=0, flat=0, flagged=0)
        for r in rows:
            y = r['years'].get(latest)
            if not y or not y['qty'] > 0:
                continue
            out['spend'] += y['purchase']
            if y.get('flag'):
                out['flagged'] += 1
            elif y['impact'] > 0:
                out['up'] += 1
            elif y['impact'] < 0:
                out['down'] += 1
            else:
                out['flat'] += 1
        out['topItems'] = reports.top_items(p)[0]
        out['topVendors'] = [{'name': n, 'years': y} for n, y in reports.top_vendors(p)[0]]
        for key, kind in (('itemChart', 'items'), ('vendorChart', 'vendors')):
            out[key] = [{'name': n, 'sub': sub, 'vals': vals} for n, sub, vals in reports.chart_groups(p, kind)]
    return out


def client_payload():
    p = analysis_payload()
    p['summary'] = _summary(p)
    p['grid'] = _page(p)
    del p['rows'], p['vendors']
    return jsonify(p)


@app.route('/api/selection', methods=['PUT'])
def put_selection():
    ds = g.store.load_dataset()
    if not ds:
        return jsonify({'error': 'no workbook loaded'}), 400
    periods, _ = flat_to_pdata(ds)
    valid = {p['id'] for p in periods}
    body = request.get_json(silent=True) or {}
    years = [y for y in (body.get('years') or []) if y in valid]
    anchor = body.get('anchor')
    if anchor not in valid or anchor not in years:
        anchor = None
    if len(years) < 2:
        anchor = None  # single-period view needs no anchor
    ds['selection'] = {'years': years, 'anchor': anchor}
    g.store.save_dataset(ds)
    g.store.add_history('selection', '%d periods, anchor %s' % (len(years), anchor or '-'))
    return client_payload()


@app.route('/')
@app.route('/index.html')
def index():
    # The portal serves /vendor-analyzer and /vendor-analyzer/ alike, so pin the base
    # for the page's relative URLs.
    with open(os.path.join(FRONTEND, 'index.html'), encoding='utf-8') as f:
        page = f.read()
    return page.replace('<head>', '<head>\n<base href="%s/">' % escape(request.script_root), 1)


@app.route('/api/ping')
def ping():
    return jsonify({'backend': True, 'authed': True, 'username': g.user['username']})


@app.route('/api/analysis')
def analysis():
    return client_payload()


@app.route('/api/items')
def items_page():
    return jsonify(_page(analysis_payload(), request.args.get('filter', 'all'),
                         request.args.get('q', ''), request.args.get('page', 1, type=int)))


def _read_workbook(raw):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        sheet = wb['Input'] if 'Input' in wb.sheetnames else wb[wb.sheetnames[0]]
        sheet.reset_dimensions()  # some exporters record a wrong sheet size
        aoa = [list(r) for r in sheet.iter_rows(values_only=True)]
    finally:
        wb.close()
    width = max((len(r) for r in aoa), default=0)
    return [r + [None] * (width - len(r)) for r in aoa]


@app.route('/api/upload', methods=['POST'])
def upload():
    f = request.files.get('file')
    if not f or not f.filename:
        return jsonify({'error': 'no file uploaded'}), 400
    try:
        periods, items = parse_workbook(_read_workbook(f.read()))
    except Exception:
        app.logger.exception('could not parse upload')
        return jsonify({'error': 'could not read that file - upload the "Vendor/Item statistics" workbook'}), 400
    if not items:
        return jsonify({'error': 'no item rows found in that file'}), 400
    ds = {'source': f.filename, 'periods': periods, 'items': items,
          'selection': {'years': [], 'anchor': None}}
    g.store.save_dataset(ds)
    g.store.add_snapshot(f.filename, {'source': f.filename, 'periods': periods, 'items': items,
                                      'records': g.store.load_records()})
    g.store.add_history('upload', f.filename)
    return client_payload()


@app.route('/api/records', methods=['POST'])
def add_record():
    rec = request.get_json(silent=True) or {}
    row, err = validate_record(rec)
    if err:
        return jsonify({'error': err}), 400
    clean = {k: rec.get(k) for k in ('vendor', 'account', 'item', 'product',
                                     'unit', 'qty', 'purchase', 'price1')}
    ds = g.store.load_dataset()
    periods, _ = flat_to_pdata(ds)
    g.store.add_record(_stamp_provenance(clean, periods, (ds or {}).get('selection')))
    g.store.add_history('record-add', '%s - %s' % (rec.get('vendor'), rec.get('item')))
    return client_payload()


@app.route('/api/records/<int:record_id>', methods=['DELETE'])
def delete_record(record_id):
    if not g.store.delete_record(record_id):
        return jsonify({'error': 'record not found'}), 404
    g.store.add_history('record-delete', '#%d' % record_id)
    return client_payload()


@app.route('/api/records', methods=['DELETE'])
def clear_records():
    g.store.clear_records()
    g.store.add_history('records-clear', '')
    return client_payload()


@app.route('/api/download')
def download():
    ds, periods, years, anchor, rows, per_year, cmp_ids, _unmapped, _sby, _vs = _comparison()
    if not years:
        return jsonify({'error': 'nothing to export yet - select periods first'}), 400
    plabel = {p['id']: p['label'] for p in periods}
    buf = io.BytesIO()
    if not cmp_ids:
        # single-period view: purchase listing, no comparison
        label = plabel.get(years[0], years[0])
        if not rows:
            return jsonify({'error': 'nothing to export yet'}), 400
        build_single_xlsx(rows, buf, label)
        g.store.add_history('export', '%d rows, %s listing' % (len(rows), label))
        return _send_bytes(buf, 'Purchase_Price_Analysis_%s.xlsx' % label.replace(' ', '_'), reports.XLSX_MIME)
    anchor_label = plabel.get(anchor, 'anchor')
    build_multi_xlsx(rows, buf, cmp_ids, anchor_label, plabel)
    total = sum(len(multi_to_flat_rows(rows, pid, anchor_label, plabel.get(pid, pid))) for pid in cmp_ids)
    names = '_'.join(plabel.get(pid, pid).replace(' ', '') for pid in cmp_ids)
    g.store.add_history('export', '%d rows across %d comparisons vs %s' % (total, len(cmp_ids), anchor_label))
    return _send_bytes(buf, 'Purchase_Price_Analysis_%s_vs_%s.xlsx' % (names, anchor_label.replace(' ', '_')),
                       reports.XLSX_MIME)


# ---------- per-output downloads and the clean PDF report ----------

def _safe(label):
    return ''.join(ch if ch.isalnum() else '_' for ch in label).strip('_') or 'export'


def _export_context(kinds):
    """Current payload, only for the views that make `kinds` exportable."""
    p = analysis_payload()
    if p['view'] not in kinds:
        return p, (jsonify({'error': 'nothing to export for the current selection'}), 400)
    if p['view'] != 'setup' and not p.get('rows'):
        return p, (jsonify({'error': 'nothing to export yet'}), 400)
    return p, None


def _send_bytes(buf, name, mime):
    # Plain Response, not send_file: the portal host's wsgi.file_wrapper cannot stream an in-memory buffer.
    return Response(buf.getvalue(), mimetype=mime,
                    headers={'Content-Disposition': 'attachment; filename="%s"' % name})


_XLSX_EXPORTS = {
    'top-items': ('compare', reports.build_top_items_xlsx, 'Top20_Products'),
    'top-vendors': ('compare', reports.build_top_vendors_xlsx, 'Top20_Vendors'),
    'detail': ('compare', None, 'Item_detail'),
    'purchases': ('single', reports.build_single_purchases_xlsx, 'Purchases'),
    'vendor-totals': ('single', reports.build_single_vendors_xlsx, 'Vendor_Totals'),
}


@app.route('/api/export/<kind>.xlsx')
def export_table(kind):
    spec = _XLSX_EXPORTS.get(kind)
    if not spec:
        return jsonify({'error': 'unknown export'}), 404
    p, err = _export_context((spec[0],))
    if err:
        return err
    buf = io.BytesIO()
    if kind == 'detail':
        reports.build_detail_xlsx(p, buf, request.args.get('filter', 'all'), request.args.get('q', ''))
    else:
        spec[1](p, buf)
    plabel = {q['id']: q['label'] for q in p['periods']}
    if spec[0] == 'compare':
        tag = '%s_vs_%s' % ('_'.join(_safe(plabel[x]) for x in p['cmpYears']), _safe(plabel[p['selection']['anchor']]))
    else:
        tag = _safe(plabel[p['selection']['years'][0]])
    g.store.add_history('export', '%s table' % kind)
    return _send_bytes(buf, '%s_%s.xlsx' % (spec[2], tag), reports.XLSX_MIME)


@app.route('/api/export/report.pdf')
def export_pdf():
    p, err = _export_context(('compare', 'single'))
    if err:
        return err
    buf = io.BytesIO()
    reports.build_pdf(p, buf)
    plabel = {q['id']: q['label'] for q in p['periods']}
    if p['view'] == 'compare':
        tag = '%s_vs_%s' % ('_'.join(_safe(plabel[x]) for x in p['cmpYears']), _safe(plabel[p['selection']['anchor']]))
    else:
        tag = _safe(plabel[p['selection']['years'][0]])
    g.store.add_history('export', 'PDF report')
    return _send_bytes(buf, 'Purchase_Price_Analysis_%s.pdf' % tag, 'application/pdf')


# ---------- history and file sessions ----------

@app.route('/api/history')
def history():
    return jsonify({'entries': g.store.list_history(), 'snapshots': g.store.list_snapshots()})


@app.route('/api/snapshots/<int:snap_id>/restore', methods=['POST'])
def restore_snapshot(snap_id):
    snap = g.store.get_snapshot(snap_id)
    if not snap:
        return jsonify({'error': 'snapshot not found'}), 404
    data = snap['data']
    ds = {'source': data.get('source'), 'periods': data.get('periods') or [],
          'items': data.get('items', []), 'selection': {'years': [], 'anchor': None}}
    g.store.save_dataset(ds)
    # Restore the manual records captured with the snapshot. Unstamped ones
    # inherit the restored dataset's OWN recorded period labels.
    periods, _ = flat_to_pdata(ds)
    ordered = _period_order(periods)
    g.store.clear_records()
    for rec in data.get('records', []):
        rec = dict(rec)
        if 'prov' not in rec and len(ordered) >= 2:
            rec['prov'] = {'base_label': ordered[0]['label'], 'base_range': ordered[0].get('range') or '',
                           'cmp_label': ordered[-1]['label'], 'cmp_range': ordered[-1].get('range') or ''}
        g.store.add_record(rec)
    g.store.add_history('snapshot-restore', snap['label'] or '')
    return client_payload()


@app.errorhandler(413)
def too_large(_e):
    return jsonify({'error': 'file too large (8 MB max)'}), 413
