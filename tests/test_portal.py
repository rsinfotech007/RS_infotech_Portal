"""Portal-integration tests: tenant isolation, access gate, no cookies, upload
limit, prefix handling, reconciliation results, paging and history cap.

Usage:  python tests/test_portal.py        (SQLite; needs frontend/dist to be built)
"""
import io
import os
import re
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateIndex, CreateTable
from werkzeug.test import Client

import dev_server
from vendor_reconciliation import db
from vendor_reconciliation_app import application

PASSED, FAILED = [], []
COOKIES, HIT = [], set()
XHR = {'X-Requested-With': 'XMLHttpRequest'}
ENGINE = create_engine('sqlite:///' + os.path.join(tempfile.mkdtemp(), 'test.db'))
dev_server.ENGINE = ENGINE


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
        'portal.engine': ENGINE, 'portal.db_prefix': 'vendor_reconciliation_'})
    return c


def ledger(n=60, tag='INV'):
    """Company ledger workbook: n invoices, amount 1000 + 10*i."""
    wb = Workbook()
    ws = wb.active
    ws.append(['Date', 'Voucher No', 'Description', 'Amount'])
    for i in range(1, n + 1):
        ws.append([datetime(2026, 8, i % 28 + 1), '%s-%04d' % (tag, 1000 + i), 'Purchase %d' % i, 1000 + 10 * i])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def vendor_text(have=49, differ=5, extra=3, tag='INV'):
    """Vendor statement text: invoices 1..have (invoice `differ` is 0.50 off) plus `extra` vendor-only ones."""
    lines = []
    for i in range(1, have + 1):
        amount = 1000 + 10 * i + (0.5 if i == differ else 0)
        lines.append('%02d-Aug-26 Sales %s-%04d %s' % (i % 28 + 1, tag, 1000 + i, format(amount, ',.2f')))
    for k in range(extra):
        lines.append('15-Aug-26 Sales %s-%04d 2,500.00' % (tag, 9001 + k))
    return '\n'.join(lines)


def reconcile(c, account=None, text=None, vendor_file=None, name='ledger.xlsx'):
    data = {'account_file': (account or ledger(), name), 'vendor_text': vendor_text() if text is None else text}
    if vendor_file:
        data['vendor_file'] = vendor_file
    return c.post('/api/reconcile', data=data, content_type='multipart/form-data', headers=XHR)


def isolation_suite():
    print('--- (a) tenant isolation ---')
    a, b = client(1, 'alice'), client(2, 'bob')
    r = reconcile(a)
    check('A reconciles', r.status_code == 200 and r.get_json()['ok'], r.get_data(as_text=True)[:200])
    token = r.get_json()['result']['id']
    mine = a.get('/api/history').get_json()
    check('A sees its own history', [h['id'] for h in mine['history']] == [token])

    check('B sees none of it', b.get('/api/history').get_json() == {'history': []})
    check("B reading A's output rows is 404", b.get('/api/results/' + token).status_code == 404)
    check("B downloading A's report is 404", b.get('/api/download/' + token).status_code == 404)
    check("B deleting A's record is 404", b.delete('/api/history/' + token, headers=XHR).status_code == 404)
    b.delete('/api/history', headers=XHR)  # B clearing ITS history must not touch A
    r = reconcile(b, ledger(3, 'BOB'), vendor_text(3, 0, 0, 'BOB'), name='b.xlsx')
    check('B reconciles its own data', r.status_code == 200 and r.get_json()['result']['matched_count'] == 3, r.get_json())
    after = a.get('/api/history').get_json()
    check("A's history is unchanged after everything B did", after == mine, after)
    check('A can still read and download its report',
          a.get('/api/results/' + token).status_code == 200 and a.get('/api/download/' + token).status_code == 200)
    check('a second user of company A shares its history',
          [h['id'] for h in client(1, 'amy').get('/api/history').get_json()['history']] == [token])
    check('A can delete its own record',
          a.delete('/api/history/' + token, headers=XHR).status_code == 200
          and a.get('/api/history').get_json() == {'history': []})


def gate_suite():
    print('--- (b) gate, CSRF, prefix ---')
    none = client(None)
    codes = {}
    for rule in application.url_map.iter_rules():
        path = rule.rule.replace('<token>', 'x').replace('<path:filename>', 'index.html')
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            codes[method, path] = none.open(path, method=method, headers=XHR).status_code
    check('company_id None gets 403 on every route and static file', set(codes.values()) == {403}, codes)
    check('the 403 is a plain page', b'<p>' in none.get('/').data and none.get('/').mimetype == 'text/html')
    check('missing portal.user is 500', application.test_client().get('/').status_code == 500)

    a = client(1)
    check('writes without X-Requested-With are 403',
          a.delete('/api/history').status_code == 403
          and a.post('/api/reconcile', data={'x': 'y'}).status_code == 403)
    check('write from a foreign Origin is 403',
          a.delete('/api/history', headers=dict(XHR, Origin='http://evil.example')).status_code == 403)
    check('/api/me derives the user from portal.user',
          a.get('/api/me').get_json() == {'logged_in': True, 'username': 'u'})
    check('login routes are gone',
          all(a.open(p, method=m, headers=XHR).status_code in (404, 405)
              for m, p in (('POST', '/api/login'), ('POST', '/api/register'), ('POST', '/api/logout'),
                           ('GET', '/login'), ('GET', '/logout'))))

    w = Client(dev_server.fake_portal)
    for path in ('/vendor-reconciliation', '/vendor-reconciliation/', '/vendor-reconciliation/index.html'):
        page = w.get(path).get_data(as_text=True)
        check('%s serves the dashboard with its base set to the prefix' % path,
              '<base href="/vendor-reconciliation/">' in page and './assets/' in page)
    asset = re.search(r'src="\./(assets/[^"]+\.js)"', page).group(1)
    check('built script and API load under the prefix',
          w.get('/vendor-reconciliation/' + asset).status_code == 200
          and w.get('/vendor-reconciliation/api/me').get_json()['logged_in'] is True)


def limit_suite():
    print('--- (d) upload limit ---')
    c = client(3)
    r = c.post('/api/reconcile', data={'account_file': (io.BytesIO(b'x' * (8 * 1024 * 1024 + 1)), 'big.xlsx'),
                                       'vendor_text': 'x'}, content_type='multipart/form-data', headers=XHR)
    check('upload over 8 MB is rejected with 413', r.status_code == 413 and '8 MB' in r.get_json()['error'], r.status_code)
    check('nothing was stored for it', c.get('/api/history').get_json() == {'history': []})
    r = reconcile(c, io.BytesIO(b'not a workbook'), 'x', name='junk.xlsx')
    check('a small unreadable file is a 400, not a 413', r.status_code == 400, r.status_code)
    r = reconcile(c, io.BytesIO(b'x'), 'x', name='evil.exe')
    check('an unsupported file type is a 400', r.status_code == 400 and 'Unsupported' in r.get_json()['error'])
    check('a missing vendor statement is a 400',
          c.post('/api/reconcile', data={'account_file': (ledger(2), 'l.xlsx')},
                 content_type='multipart/form-data', headers=XHR).status_code == 400)
    check('a failed upload stored nothing', c.get('/api/history').get_json() == {'history': []})


def results_suite():
    print('--- results, paging, report, history cap ---')
    c = client(4)
    r = reconcile(c).get_json()
    res = r['result']
    check('counts are right: 60 ledger, 52 vendor, 49 matched, 1 difference',
          (res['account_count'], res['vendor_count'], res['matched_count'], res['differences'])
          == (60, 52, 49, 1), res)
    check('unmatched counts: 11 company-only, 3 vendor-only',
          (res['unmatched_account'], res['unmatched_vendor']) == (11, 3), res)
    check('the response carries no row list', 'rows' not in r)
    tok = res['id']
    p1 = c.get('/api/results/' + tok).get_json()
    p3 = c.get('/api/results/%s?page=3' % tok).get_json()
    check('output rows are paged at 25', len(p1['rows']) == 25 and p1['pages'] == 3 and p1['total'] == 63
          and len(p3['rows']) == 13 and p3['page'] == 3, (p1['pages'], p1['total']))
    seen = {(x['reference'], x['status']) for n in (1, 2, 3)
            for x in c.get('/api/results/%s?page=%d' % (tok, n)).get_json()['rows']}
    check('the pages cover every row once', len(seen) == 63, len(seen))
    check('page is clamped', c.get('/api/results/%s?page=99' % tok).get_json()['page'] == 3)
    diff = c.get('/api/results/%s?q=amount difference' % tok).get_json()
    check('search matches the status server-side', diff['matched'] == 1 and diff['rows'][0]['difference'] == -0.5, diff)
    only = c.get('/api/results/%s?q=vendor statement only' % tok).get_json()
    check('vendor-only entries are listed', only['matched'] == 3 and only['rows'][0]['vendor_amount'] == 2500.0, only)
    dated = c.get('/api/results/%s?from=2026-08-15&to=2026-08-15' % tok).get_json()
    check('date filters apply', dated['matched'] > 0 and all(r['date'] == '2026-08-15' for r in dated['rows']), dated['matched'])

    r = c.get('/api/download/' + tok)
    wb = load_workbook(io.BytesIO(r.data))
    check('the Excel report downloads with both sheets',
          r.status_code == 200 and wb.sheetnames == ['Reconciliation', 'Audit Trail'], wb.sheetnames)
    pdf_free = reconcile(c, ledger(2), 'x\n', name='l.xlsx').status_code
    check('a vendor statement with no transactions is not a crash', pdf_free == 200, pdf_free)

    c = client(5)
    for i in range(27):
        reconcile(c, ledger(2), vendor_text(2, 0, 0), name='n%d.xlsx' % i)
    hist = c.get('/api/history').get_json()['history']
    check('history is capped at 25, newest first',
          len(hist) == 25 and hist[0]['account_name'] == 'n26.xlsx', (len(hist), hist[0]['account_name']))
    gone = db.Store(ENGINE, 'vendor_reconciliation_', 5)
    check('older reports and rows were removed with their history rows', len(gone.list()) == 25)


def strict_file_wrapper(f, size=8192):
    """Like servers (Passenger/LiteSpeed) whose wsgi.file_wrapper needs a real file descriptor."""
    f.fileno()
    return iter(lambda: f.read(size), b'')


def download_suite():
    print('--- download on a server with a strict file wrapper ---')
    c = client(6)
    c.environ_base['wsgi.file_wrapper'] = strict_file_wrapper
    token = reconcile(c).get_json()['result']['id']
    r = c.get('/api/download/' + token)
    check('the Excel report downloads', r.status_code == 200 and r.data[:2] == b'PK'
          and 'attachment' in r.headers.get('Content-Disposition', ''), r.status_code)


def schema_suite():
    print('--- schema ---')
    md = db.define_tables('vendor_reconciliation_')
    names = inspect(ENGINE).get_table_names()
    check('only prefixed tables are created', names and all(t.startswith('vendor_reconciliation_') for t in names), names)
    check('every table has an indexed company_id', all(
        any('company_id' in i.columns for i in t.indexes) for t in md.tables.values()))
    ddl = ''.join(str(CreateTable(t).compile(dialect=mysql.dialect())) for t in md.sorted_tables)
    ddl += ''.join(str(CreateIndex(i).compile(dialect=mysql.dialect())) for t in md.sorted_tables for i in t.indexes)
    check('DDL compiles for MariaDB/MySQL with LONGTEXT and LONGBLOB for the large columns',
          ddl.count('LONGTEXT') == 1 and ddl.count('LONGBLOB') == 1, ddl)


def main():
    isolation_suite()
    gate_suite()
    limit_suite()
    results_suite()
    download_suite()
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
