"""Portal-integration tests: tenant isolation, access gate, no cookies, upload
limit, prefix handling, plus the calculation and export regressions.

Usage:  python tests/test_portal.py        (SQLite; no server needed)
"""
import io
import os
import random
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateIndex, CreateTable
from werkzeug.test import Client

import dev_server
from vendor_analyzer import db, transform
from vendor_analyzer_app import application

PASSED, FAILED = [], []
COOKIES, HIT = [], set()
XHR = {'X-Requested-With': 'XMLHttpRequest'}
TMP = tempfile.mkdtemp()
ENGINE = create_engine('sqlite:///' + os.path.join(TMP, 'test.db'))


def check(name, cond, extra=''):
    (PASSED if cond else FAILED).append(name)
    print(('PASS ' if cond else 'FAIL ') + name + ((' :: ' + str(extra)) if extra and not cond else ''))


@application.after_request
def _spy(resp):
    """Record every Set-Cookie and which routes the suite reached."""
    from flask import request
    COOKIES.extend(resp.headers.getlist('Set-Cookie'))
    if request.url_rule:
        HIT.add((request.url_rule.rule, request.method))
    return resp


def client(company_id, username='u'):
    c = application.test_client()
    c.environ_base.update({
        'portal.user': {'id': 1, 'username': username, 'company_id': company_id, 'role': 'member'},
        'portal.engine': ENGINE, 'portal.db_prefix': 'vendor_analyzer_'})
    return c


def upload(c, buf, name='wb.xlsx'):
    return c.post('/api/upload', data={'file': (buf, name)}, content_type='multipart/form-data', headers=XHR)


def select(c, years, anchor=None):
    return c.put('/api/selection', json={'years': years, 'anchor': anchor}, headers=XHR)


def workbook(vendors, rows_of):
    """3 periods (2024, 2025, Aug 2026). rows_of(vendor_index) -> item rows."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'Input'
    for _ in range(5):
        ws.append([None] * 11)
    hdr = [None] * 11
    hdr[2] = 'Period 1: 01-01-2024 to 31-12-2024'
    hdr[5] = 'Period 2: 01-01-2025 to 31-12-2025'
    hdr[8] = 'Period 3 : 01-08-2026 to 31-08-2026'
    ws.append(hdr)
    for vi, name in enumerate(vendors):
        ws.append(['Vendor account : 0000000%d' % (vi + 1), 'Name : ' + name] + [None] * 9)
        ws.append(['Item number', 'Product name'] + ['Quantity', 'Unit', 'Purchase'] * 3)
        for row in rows_of(vi):
            ws.append(row)
        ws.append(['Total'] + [None] * 10)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def widget_wb():
    """WIDGET unit price 100 -> 110 -> 120."""
    return workbook(['TEST TRADERS'], lambda _v: [
        ['78000001', 'WIDGET', 10, 'Pcs', 1000, 10, 'Pcs', 1100, 10, 'Pcs', 1200]])


def rich_wb(nvend=3, nitems=5):
    random.seed(7)
    names = ['VENDOR UNIT %d LIMITED' % i for i in range(nvend)]

    def rows(vi):
        out = []
        for k in range(nitems):
            base = random.uniform(40, 900)
            q = [random.randint(5, 400) for _ in range(3)]
            p = [base, base * random.uniform(0.9, 1.25), base * random.uniform(0.85, 1.4)]
            line = ['%d' % (78000001 + vi * nitems + k), 'STAINLESS STEEL FITTING %d' % k]
            for i in range(3):
                line += [q[i], 'Pcs', round(q[i] * p[i], 2)]
            out.append(line)
        return out
    return workbook(names, rows)


def isolation_suite():
    print('--- (a) tenant isolation ---')
    a, b = client(1, 'alice'), client(2, 'bob')
    check('A uploads', upload(a, widget_wb(), 'a.xlsx').status_code == 200)
    select(a, ['p1', 'p2'], 'p1')
    a.post('/api/records', json={'vendor': 'A-VENDOR', 'item': '78000002', 'product': 'A', 'unit': 'Pcs',
                                 'qty': 1, 'purchase': 100}, headers=XHR)
    mine = a.get('/api/analysis').get_json()
    rec_id = mine['records'][0]['id']
    snap_id = a.get('/api/history').get_json()['snapshots'][0]['id']

    theirs = b.get('/api/analysis').get_json()
    check('B sees no workbook, rows or records of A',
          theirs['source'] is None and theirs['records'] == [] and theirs['grid']['rows'] == [], theirs)
    hist = b.get('/api/history').get_json()
    check('B sees no history or snapshots of A', hist == {'entries': [], 'snapshots': []}, hist)
    check('B gets no items of A', b.get('/api/items?q=widget').get_json()['rows'] == [])
    check('B cannot export A data',
          b.get('/api/download').status_code == 400 and b.get('/api/export/report.pdf').status_code == 400
          and b.get('/api/export/detail.xlsx').status_code == 400)
    check("B restoring A's snapshot is 404",
          b.post('/api/snapshots/%d/restore' % snap_id, headers=XHR).status_code == 404)
    check("B deleting A's record is 404",
          b.delete('/api/records/%d' % rec_id, headers=XHR).status_code == 404)
    check('B cannot select on A workbook', select(b, ['p1']).status_code == 400)
    b.delete('/api/records', headers=XHR)
    b.post('/api/records', json={'company_id': 1, 'vendor': 'B-VENDOR', 'item': '78000003', 'product': 'B',
                                 'unit': 'Pcs', 'qty': 1, 'purchase': 5}, headers=XHR)
    upload(b, rich_wb(), 'b.xlsx')
    b.put('/api/selection?company_id=1', json={'company_id': 1, 'years': ['p2']}, headers=XHR)
    after = a.get('/api/analysis').get_json()
    check("A's workbook, selection and records are unchanged after everything B did",
          after == mine, {'before': mine['records'], 'after': after['records']})
    check('A keeps exactly its own snapshot',
          [s['id'] for s in a.get('/api/history').get_json()['snapshots']] == [snap_id])
    check('a second user of company A shares its data',
          client(1, 'amy').get('/api/analysis').get_json()['source'] == 'a.xlsx')
    check('A can restore its own snapshot',
          a.post('/api/snapshots/%d/restore' % snap_id, headers=XHR).status_code == 200)
    new_id = a.post('/api/records', json={'vendor': 'A2', 'item': '78000004', 'product': 'A', 'unit': 'Pcs',
                                          'qty': 1, 'purchase': 1}, headers=XHR).get_json()['records'][-1]['id']
    check('A can delete its own record', a.delete('/api/records/%d' % new_id, headers=XHR).status_code == 200)


def gate_suite():
    print('--- (b) gate, CSRF, prefix ---')
    none = client(None)
    codes = {}
    for rule in application.url_map.iter_rules():
        path = rule.rule.replace('<int:snap_id>', '1').replace('<int:record_id>', '1')
        path = path.replace('<kind>', 'detail').replace('<path:filename>', 'app.js')
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            codes[method, path] = none.open(path, method=method, headers=XHR).status_code
    check('company_id None gets 403 on every route and static file', set(codes.values()) == {403}, codes)
    check('the 403 is a plain page', b'<p>' in none.get('/').data and none.get('/').mimetype == 'text/html')
    check('missing portal.user is 500', application.test_client().get('/').status_code == 500)

    a = client(1)
    check('write without X-Requested-With is 403',
          a.delete('/api/records').status_code == 403 and a.put('/api/selection', json={}).status_code == 403)
    check('write from a foreign Origin is 403',
          a.delete('/api/records', headers=dict(XHR, Origin='http://evil.example')).status_code == 403)
    ping = a.get('/api/ping').get_json()
    check('ping derives authed + username from portal.user', ping['authed'] is True and ping['username'] == 'u')
    check('login routes are gone',
          all(a.open(p, method=m, headers=XHR).status_code in (404, 405)
              for m, p in (('POST', '/api/login'), ('GET', '/api/logout'), ('GET', '/api/admin/users'),
                           ('POST', '/api/account/password'))))

    dev_server.ENGINE = ENGINE
    w = Client(dev_server.fake_portal)
    for path in ('/vendor-analyzer', '/vendor-analyzer/', '/vendor-analyzer/index.html'):
        page = w.get(path).get_data(as_text=True)
        check('%s serves the dashboard with its base set to the prefix' % path,
              '<base href="/vendor-analyzer/">' in page and 'Back to my apps' in page and 'loginForm' not in page)
    check('script and API load under the prefix',
          w.get('/vendor-analyzer/app.js').status_code == 200
          and w.get('/vendor-analyzer/api/ping').get_json()['authed'] is True)


def limit_suite():
    print('--- (d) upload limit ---')
    c = client(3)
    r = upload(c, io.BytesIO(b'x' * (8 * 1024 * 1024 + 1)), 'big.xlsx')
    check('upload over 8 MB is rejected with 413', r.status_code == 413 and '8 MB' in r.get_json()['error'],
          r.status_code)
    check('nothing was stored for it', c.get('/api/history').get_json() == {'entries': [], 'snapshots': []})
    r = upload(c, io.BytesIO(b'x' * 1000), 'junk.xlsx')
    check('a small unreadable file is a 400, not a 413', r.status_code == 400, r.status_code)


def calc_suite():
    print('--- calculations, pagination, caps, exports ---')
    c = client(4)
    upload(c, widget_wb())
    p = c.get('/api/analysis').get_json()
    check('periods detected; no rows before a selection',
          p['view'] == 'setup' and [q['label'] for q in p['periods']] == ['2024', '2025', '2026']
          and p['grid']['rows'] == [], p)
    p = select(c, ['p1', 'p2', 'p3'], 'p3').get_json()
    row = p['grid']['rows'][0]
    check('anchor = latest year compares the earlier years against it',
          p['cmpYears'] == ['p1', 'p2'] and abs(row['anchor_price'] - 120) < .01
          and abs(row['years']['p1']['impact'] + 200) < .01 and abs(row['years']['p2']['impact'] + 100) < .01, row)
    check('summary counts the latest comparison year',
          p['summary']['down'] == 1 and p['summary']['up'] == 0 and abs(p['summary']['spend'] - 1100) < .01,
          p['summary'])
    wb = load_workbook(io.BytesIO(c.get('/api/download').data))
    check('export has one sheet per comparison', wb.sheetnames == ['2024 vs 2026', '2025 vs 2026'], wb.sheetnames)
    p = select(c, ['p2']).get_json()
    check('single year is a purchase listing',
          p['view'] == 'single' and abs(p['grid']['rows'][0]['price'] - 110) < .01
          and p['summary']['vendors'][0]['spend'] == 1100, p)
    r = c.get('/api/download')
    check('single-year export works', r.status_code == 200 and load_workbook(io.BytesIO(r.data)).sheetnames == ['2025'])
    for kind in ('purchases', 'vendor-totals'):
        check('%s xlsx downloads' % kind, c.get('/api/export/%s.xlsx' % kind).data[:2] == b'PK')

    upload(c, rich_wb(nvend=30, nitems=2), 'big.xlsx')
    p = select(c, ['p1', 'p2', 'p3'], 'p1').get_json()
    check('grid is paged at 25 rows and the payload carries no full row list',
          len(p['grid']['rows']) == 25 and p['grid']['pages'] == 3 and p['grid']['total'] == 60
          and 'rows' not in p and len(p['summary']['topItems']) == 20, p['grid']['pages'])
    pages = [c.get('/api/items?page=%d' % n).get_json()['rows'] for n in (1, 2, 3)]
    check('the pages cover every row once',
          len({(r['vendor'], r['item']) for pg in pages for r in pg}) == 60 and len(pages[2]) == 10)
    up = c.get('/api/items?filter=up&q=unit 1&page=99').get_json()
    check('filter + search apply server-side; page is clamped',
          up['page'] == up['pages'] and up['rows'] and
          all(r['years'][p['latest']]['impact'] > 0 and 'unit 1' in r['vendor'].lower() for r in up['rows']), up['page'])
    for kind in ('top-items', 'top-vendors', 'detail'):
        r = c.get('/api/export/%s.xlsx' % kind)
        check('%s xlsx downloads' % kind, r.status_code == 200 and r.data[:2] == b'PK', r.status_code)
    r = c.get('/api/export/report.pdf')
    check('PDF report downloads', r.status_code == 200 and r.data[:5] == b'%PDF-', r.status_code)

    for _ in range(45):
        select(c, ['p1', 'p2'], 'p1')
    for i in range(5):
        upload(c, widget_wb(), 'snap%d.xlsx' % i)
    h = c.get('/api/history').get_json()
    check('history capped at 40, snapshots at 4 (newest kept)',
          len(h['entries']) == 40 and len(h['snapshots']) == 4 and h['snapshots'][0]['label'] == 'snap4.xlsx',
          (len(h['entries']), [s['label'] for s in h['snapshots']]))


def schema_suite():
    print('--- schema ---')
    md = db.define_tables('vendor_analyzer_')
    names = inspect(ENGINE).get_table_names()
    check('only prefixed tables are created', names and all(t.startswith('vendor_analyzer_') for t in names), names)
    check('every table has an indexed company_id', all(
        t.c.company_id.primary_key or any('company_id' in i.columns for i in t.indexes) for t in md.tables.values()))
    ddl = ''.join(str(CreateTable(t).compile(dialect=mysql.dialect())) for t in md.sorted_tables)
    ddl += ''.join(str(CreateIndex(i).compile(dialect=mysql.dialect()))
                   for t in md.sorted_tables for i in t.indexes)
    check('DDL compiles for MariaDB/MySQL with LONGTEXT for the large columns', ddl.count('LONGTEXT') == 2, ddl)


def flag_suite():
    print('--- flagged items ---')
    c = client(5)
    upload(c, workbook(['FLAG CO'], lambda _v: [
        ['78000001', 'OK', 10, 'Pcs', 1000, 0, '', 0, 10, 'Pcs', 1200],
        ['78000002', 'NO ANCHOR', 0, '', 0, 0, '', 0, 5, 'Pcs', 500],
        ['78000003', 'UNIT CHANGED', 10, 'Pcs', 1000, 0, '', 0, 2, 'Box', 900]]))
    r = select(c, ['p1', 'p3'], 'p1')
    p = r.get_json() if r.status_code == 200 else {}
    check('items without a usable anchor price are flagged, not a crash',
          r.status_code == 200 and p['summary']['flagged'] == 2 and p['summary']['up'] == 1, p.get('summary'))
    rows = c.get('/api/items?filter=flagged').get_json()['rows']
    check('the flagged filter returns exactly those', sorted(x['item'] for x in rows) == ['78000002', '78000003'], rows)
    check('flagged rows export to PDF', c.get('/api/export/report.pdf').status_code == 200)


def strict_file_wrapper(f, size=8192):
    """Like servers (Passenger/LiteSpeed) whose wsgi.file_wrapper needs a real file descriptor."""
    f.fileno()
    return iter(lambda: f.read(size), b'')


def download_suite():
    print('--- downloads on a server with a strict file wrapper ---')
    c = client(6)
    c.environ_base['wsgi.file_wrapper'] = strict_file_wrapper
    upload(c, rich_wb(), 'd.xlsx')
    select(c, ['p1', 'p2', 'p3'], 'p1')
    for path, magic in (('/api/download', b'PK'), ('/api/export/top-items.xlsx', b'PK'),
                        ('/api/export/detail.xlsx', b'PK'), ('/api/export/report.pdf', b'%PDF-')):
        r = c.get(path)
        check('%s downloads' % path, r.status_code == 200 and r.data[:len(magic)] == magic
              and 'attachment' in r.headers.get('Content-Disposition', ''), r.status_code)


def label_suite():
    check('full-year range labels as bare year', transform.period_label('01-01-2025 to 31-12-2025') == '2025')
    check('cross-year range labels as end year', transform.period_label('01-04-2025 to 31-03-2026') == '2026')
    check('one-month range is partial', transform.period_is_partial('01-08-2026 to 31-08-2026') is True)


def main():
    label_suite()
    isolation_suite()
    gate_suite()
    limit_suite()
    calc_suite()
    download_suite()
    flag_suite()
    schema_suite()
    print('--- (c) no cookies ---')
    want = {(r.rule, m) for r in application.url_map.iter_rules() for m in r.methods - {'HEAD', 'OPTIONS'}}
    check('the suite reached every route', not want - HIT, want - HIT)
    check('no response set a cookie', COOKIES == [], COOKIES[:3])
    print('\nPASSED: %d  FAILED: %d' % (len(PASSED), len(FAILED)))
    if FAILED:
        print('FAILURES:')
        for f in FAILED:
            print(' -', f)
        sys.exit(1)


if __name__ == '__main__':
    main()
