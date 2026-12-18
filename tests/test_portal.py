"""Tests: statement readers, matching + control check, tenant isolation, access gate, no cookies,
upload limit, prefix handling, paging, history cap and downloads.

Usage:  python tests/test_portal.py        (SQLite; needs frontend/dist built and `pip install reportlab`)
The fixtures are synthetic statements in the same layouts as the real ones (a multi-vendor Excel statement
and a vendor ledger PDF); no company data is used.
"""
import io
import os
import re
import sys
import tempfile
from datetime import date, datetime
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from openpyxl import Workbook, load_workbook
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import mysql
from sqlalchemy.schema import CreateIndex, CreateTable
from werkzeug.test import Client

import dev_server
from vendor_reconciliation import db, reconciliation, statements
from vendor_reconciliation_app import application

PASSED, FAILED = [], []
COOKIES, HIT = [], set()
XHR = {'X-Requested-With': 'XMLHttpRequest'}
ENGINE = create_engine('sqlite:///' + os.path.join(tempfile.mkdtemp(), 'test.db'))
dev_server.ENGINE = ENGINE
D = Decimal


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


# ------------------------------------------------------------------------------------------ fixtures

def d(day, month=4):
    return date(2026, month, day)


def company_xlsx(blocks, to=d(31, 5)):
    """Multi-vendor company statement. block: name, account, opening (payable), entries [(date, voucher,
    invoice, description, amount)] with amount as the books show it (invoice negative, payment positive)."""
    wb = Workbook()
    ws = wb.active
    ws.cell(2, 2, 'Vendor account statement')
    ws.cell(2, 29, 'Page 1 of 1')
    ws.cell(4, 29, '24-11-2026\n16:20')
    ws.cell(6, 2, 'WIKA Process Solutions India Pvt. Ltd.')
    ws.cell(10, 2, 'From date : ')
    ws.cell(10, 5, datetime(2026, 4, 1))
    ws.cell(10, 13, to)
    r = 12
    for b in blocks:
        ws.cell(r, 2, 'Name : ')
        ws.cell(r, 7, b['name'])
        ws.cell(r + 7, 2, 'Vendor account : ')
        ws.cell(r + 7, 7, b['account'])
        ws.cell(r + 10, 2, 'Invoice account : ')
        ws.cell(r + 10, 7, b['account'])
        r += 15
        for col, head in ((2, 'Date'), (3, 'Voucher'), (9, 'Invoice'), (11, 'Description'), (21, 'Amount')):
            ws.cell(r, col, head)
        r += 1
        ws.cell(r, 2, datetime(2026, 4, 1))
        ws.cell(r, 11, 'Opening')
        ws.cell(r, 21, float(-b['opening']))
        total = -b['opening']
        for when, voucher, invoice, description, amount in b['entries']:
            r += 1
            ws.cell(r, 2, datetime.combine(when, datetime.min.time()))
            ws.cell(r, 3, voucher)
            ws.cell(r, 9, invoice)
            ws.cell(r, 11, description)
            ws.cell(r, 21, float(amount))
            total += D(str(amount))
        r += 1
        ws.cell(r, 2, datetime.combine(to, datetime.min.time()))
        ws.cell(r, 11, 'Closing')
        ws.cell(r, 21, float(total))
        r += 4
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def vendor_pdf(opening, entries, skew=False):
    """Vendor ledger PDF with the real column positions. entries: [(date, doc_type, description, doc_no,
    narration, debit, credit)]; opening is Dr-positive. skew=True corrupts one running balance."""
    from reportlab.pdfgen import canvas
    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=(595, 841))
    per_page = 12
    pages = [entries[i:i + per_page] for i in range(0, len(entries), per_page)] or [[]]
    balance, total_dr, total_cr = D(opening), D('0'), D('0')

    def text(x, top, s, right=False):
        cv.setFont('Helvetica', 8)
        (cv.drawRightString if right else cv.drawString)(x, 841 - top - 8, s)

    def fmt(x):
        return '{:,.2f}'.format(x)
    for n, chunk in enumerate(pages, 1):
        text(229, 31, 'Test Vendor Co.')
        text(40, 47, 'Plot 1 Test Road Industrial Area')
        text(122, 64, 'WIKA PROCESS SOLUTIONS INDIA PRIVATE LIMITED')
        text(216, 84, 'Ledger from 01-Apr-26 to 30-Apr-26')
        for x, label in ((17, 'Posting'), (47, 'Date'), (69, 'Document'), (213, 'Description'), (353, 'Debit'),
                         (427, 'Credit'), (499, 'Running'), (533, 'Balance')):
            text(x, 102, label)
        text(69, 111, 'Type/No.')
        top = 122
        if n == 1:
            text(149, top, 'Opening Balance')
            text(531, top, fmt(D(opening)), right=True)
            text(538, top, 'Dr')
            top += 15
        for when, doc_type, desc, doc_no, narration, debit, credit in chunk:
            balance += D(str(debit)) - D(str(credit))
            total_dr += D(str(debit))
            total_cr += D(str(credit))
            shown = balance + (1 if skew and when == entries[1][0] else 0)
            text(20, top, when.strftime('%d/%m/%Y'))
            if doc_type:
                text(72, top, doc_type)
            text(149, top, desc)
            amount, edge = (D(str(debit)), 396) if debit else (D(str(credit)), 469)
            text(edge, top, fmt(amount), right=True)
            text(524, top, fmt(abs(shown)), right=True)
            text(531, top, 'Dr' if shown >= 0 else 'Cr')
            text(72, top + 7, doc_no)
            text(33, top + 8, 'GLE')
            text(145, top + 25, narration)
            top += 41
        if n == len(pages):
            text(17, top, 'Closing Balance')
            text(396, top, fmt(total_dr), right=True)
            text(469, top, fmt(total_cr), right=True)
            text(524, top, fmt(abs(balance)), right=True)
            text(531, top, 'Dr' if balance >= 0 else 'Cr')
        text(17, 800, 'TESTGROUP\\USER 12/10/2026')
        text(270, 812, 'Page No. : %d of %d' % (n, len(pages)))
        cv.showPage()
    cv.save()
    return buf.getvalue()


def scenario(extra=0):
    """Vendor 0001 with a known set of differences plus `extra` matching invoices; a second vendor block
    (0002) that must be ignored. Returns (company xlsx bytes, vendor pdf bytes)."""
    books = [  # (date, voucher, invoice, description, amount)
        (d(3), 'INV30001001', 'SIGLE2627/001', '', -5000),
        (d(5), 'INV30001002', 'SIGLE2627/002', '', -3000),
        (d(7), 'INV30001003', 'SIGLE2627/003', '', D('-700.50')),
        (d(10), 'JMP0000001', '', 'TEST VENDOR CO.', 2000),
        (d(20), 'JMP0000002', '', 'TEST VENDOR CO.', 1500),
        (d(22), 'DN30000100', 'Reject 7', '', 300),
        (d(25), 'INV30001009', 'SIGLE2627/009', '', -444),
        (d(24), 'INV30002000', 'SCGGLE2627/00005', 'Credit note for cash discount', 100),
        (d(26), 'DN30000999', 'Reject 12', '', 250),
        (d(10, 5), 'JMP0000003', '', 'TEST VENDOR CO.', 100),
    ]
    vendor = [  # (date, doc_type, description, doc_no, narration, debit, credit)
        (d(3), 'Invoice', 'DOMESTIC SALE', 'SIGLE2627/001', '(Sales-Invoice A/G Bill No.1)', 5000, 0),
        (d(5), 'Invoice', 'DOMESTIC SALE', 'SIGLE2627/002', '(Sales-Invoice A/G Bill No.2)', 3000, 0),
        (d(7), 'Invoice', 'DOMESTIC SALE', 'SIGLE2627/003', '(Sales-Invoice A/G Bill No.3)', 700, 0),
        (d(10), 'Payment', 'KOTAK BANK', 'BRV/GLE/100426/001', 'BEING AMT. RECEIVED', 0, 2000),
        (d(12), 'Invoice', 'DOMESTIC SALE', 'SIGLE2627/777', '(Sales-Invoice A/G Bill No.777)', 900, 0),
        (d(15), '', 'TDS DEDUCTED BY PARTY (F.Y. 2026-27)', 'JV/GLE/150426/0009', 'BEING TDS DEDUCTED', 0, 50),
        (d(24), 'Credit Memo', 'CASH DISCOUNT', 'SCGGLE2627/00005', '(Sales-Credit MemoA/GSIGLE2627/001)', 0, 100),
        (d(26), 'Credit Memo', 'OTHER DISCOUNT', 'SCGGLE2627/00006', '(Sales-Credit MemoA/GDN30000999 Date-26/04/26)', 0, 250),
    ]
    for k in range(extra):
        day = d(1 + k % 27, 4)
        ref = 'SIGLE2627/9%03d' % k
        books.append((day, 'INV3009%04d' % k, ref, '', -(100 + k)))
        vendor.append((day, 'Invoice', 'DOMESTIC SALE', ref, '(Sales-Invoice A/G Bill No.%d)' % k, 100 + k, 0))
    books.sort(key=lambda e: e[0])
    vendor.sort(key=lambda e: e[0])
    other = {'name': 'OTHER VENDOR', 'account': '00000002', 'opening': D('50.00'),
             'entries': [(d(2), 'INV30009999', 'OV/1', '', -75)]}
    blocks = [{'name': 'TEST VENDOR CO.', 'account': '00000001', 'opening': D('1000.00'), 'entries': books}, other]
    return company_xlsx(blocks), vendor_pdf(D('1400.00'), vendor)


COMPANY, VENDOR = scenario()


def reconcile(c, company=None, vendor=None, vendor_name='00000001.pdf', **form):
    data = {'account_file': (io.BytesIO(company or COMPANY), 'Account statement.xlsx'),
            'vendor_file': (io.BytesIO(vendor or VENDOR), vendor_name)}
    data.update(form)
    return c.post('/api/reconcile', data=data, content_type='multipart/form-data', headers=XHR)


# --------------------------------------------------------------------------------------------- suites

def engine_suite():
    print('--- statement readers and matching ---')
    company = statements.parse_company_statement(COMPANY, '00000001')
    vendor = statements.parse_vendor_pdf(VENDOR)
    check('company reader picks the right vendor block',
          company['party'] == 'TEST VENDOR CO.' and len(company['entries']) == 10 and company['opening'] == D('1000.00'),
          (company['party'], len(company['entries'])))
    check('company reader: the account number may omit leading zeros',
          statements.parse_company_statement(COMPANY, '2')['party'] == 'OTHER VENDOR')
    check('vendor reader: balances, period and entries',
          vendor['opening'] == D('1400.00') and vendor['closing'] == D('8600.00') and len(vendor['entries']) == 8
          and vendor['to'] == d(30) and vendor['entries'][3]['payable'] == D('-2000.00'), vendor['closing'])
    check('vendor reader: document numbers and narration come from the lines below',
          vendor['entries'][0]['doc_no'] == 'SIGLE2627/001' and 'Bill No.1' in vendor['entries'][0]['narration']
          and vendor['entries'][5]['doc_type'] == '', vendor['entries'][0])
    r = reconciliation.reconcile(company, vendor)
    by = {k: sorted(i['amount'] for i in r['items'] if i['cat'] == k) for k in 'ABCDE'}
    check('control check is exactly zero', r['control'] == D('0.00'), r['control'])
    check('balances: vendor 8,600.00, company 5,994.50 at the vendor cutoff',
          r['balance_vendor'] == D('8600.00') and r['balance_company'] == D('5994.50'), (r['balance_vendor'], r['balance_company']))
    check('A: payment in company not in vendor', by['A'] == [D('1500.00')], by['A'])
    check('B: debit note in company not in vendor (the matched one is not listed)', by['B'] == [D('300.00')], by['B'])
    check('C: invoice only in the company (-444) and only in the vendor (+900)',
          by['C'] == [D('-444.00'), D('900.00')], by['C'])
    check('D: amount difference on a matched invoice', by['D'] == [D('-0.50')], by['D'])
    check('E: opening difference and the vendor-only TDS', by['E'] == [D('-50.00'), D('400.00')], by['E'])
    check('matching: references, a voucher named in the narration, then amounts',
          r['counts'] == {'company': 9, 'vendor': 8, 'matched': 6, 'unmatched_company': 3, 'unmatched_vendor': 2}, r['counts'])
    check('company entries after the cutoff are left out and counted', len(r['ignored_after']) == 1)
    late = reconciliation.reconcile(company, vendor, d(31, 5))
    check('a later as-at date brings those entries in as category E and still balances',
          late['control'] == D('0.00') and any(i['cat'] == 'E' and 'after the vendor ledger ends' in i['label'] for i in late['items']),
          late['control'])
    wb = load_workbook(io.BytesIO(reconciliation.make_report(r).getvalue()))
    ws = wb['Reconciliation']
    formula = next(ws.cell(i, 7).value for i in range(1, 30) if str(ws.cell(i, 7).value).startswith('=G5'))
    value = eval(re.sub(r'G(\d+)', lambda m: repr(float(ws['G' + m.group(1)].value)), formula[1:]))
    check('report: bridge, control formula evaluates to zero, sections and audit trail',
          wb.sheetnames == ['Reconciliation', 'Audit Trail'] and round(value, 2) == 0
          and ws['B5'].value.startswith('Balance as per Test Vendor Co. ledger')
          and wb['Audit Trail'].max_row == 1 + len(r['items']), (formula, value))

    try:
        statements.parse_company_statement(COMPANY)
        ok = False
    except ValueError as e:
        ok = 'give the vendor account number' in str(e)
    check('several vendors and no account number is an error that says what to do', ok)
    try:
        statements.parse_company_statement(COMPANY, '00000099')
        ok = False
    except ValueError as e:
        ok = '00000001' in str(e) and '00000002' in str(e)
    check('an unknown account number lists the accounts that exist', ok)
    try:
        statements.parse_vendor_pdf(vendor_pdf(D('1400.00'), [
            (d(3), 'Invoice', 'X', 'A/1', 'n', 10, 0), (d(4), 'Invoice', 'X', 'A/2', 'n', 20, 0)], skew=True))
        ok = False
    except ValueError as e:
        ok = 'does not add up' in str(e)
    check('a vendor PDF whose running balance does not add up is refused', ok)
    broken = load_workbook(io.BytesIO(COMPANY))
    ws = broken.active
    row = next(i for i in range(1, 60) if ws.cell(i, 11).value == 'Closing')
    ws.cell(row, 21, 1.0)
    buf = io.BytesIO()
    broken.save(buf)
    try:
        statements.parse_company_statement(buf.getvalue(), '00000001')
        ok = False
    except ValueError as e:
        ok = 'does not add up' in str(e)
    check('a company statement whose closing line does not add up is refused', ok)


def isolation_suite():
    print('--- (a) tenant isolation ---')
    a, b = client(1, 'alice'), client(2, 'bob')
    r = reconcile(a)
    check('A reconciles', r.status_code == 200 and r.get_json()['ok'], r.get_data(as_text=True)[:300])
    token = r.get_json()['result']['id']
    mine = a.get('/api/history').get_json()
    check('A sees its own history', [h['id'] for h in mine['history']] == [token])
    check('B sees none of it', b.get('/api/history').get_json() == {'history': []})
    check("B reading A's output rows is 404", b.get('/api/results/' + token).status_code == 404)
    check("B downloading A's report is 404", b.get('/api/download/' + token).status_code == 404)
    check("B deleting A's record is 404", b.delete('/api/history/' + token, headers=XHR).status_code == 404)
    b.delete('/api/history', headers=XHR)  # B clearing ITS history must not touch A
    check('B reconciles its own data', reconcile(b).status_code == 200)
    check("A's history is unchanged after everything B did", a.get('/api/history').get_json() == mine)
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
          a.delete('/api/history').status_code == 403 and a.post('/api/reconcile', data={'x': 'y'}).status_code == 403)
    check('write from a foreign Origin is 403',
          a.delete('/api/history', headers=dict(XHR, Origin='http://evil.example')).status_code == 403)
    check('/api/me derives the user from portal.user', a.get('/api/me').get_json() == {'logged_in': True, 'username': 'u'})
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
    print('--- (d) upload limit and input checks ---')
    c = client(3)
    r = c.post('/api/reconcile', data={'account_file': (io.BytesIO(b'x' * (8 * 1024 * 1024 + 1)), 'big.xlsx'),
                                       'vendor_file': (io.BytesIO(b'x'), '1.pdf')},
               content_type='multipart/form-data', headers=XHR)
    check('upload over 8 MB is rejected with 413', r.status_code == 413 and '8 MB' in r.get_json()['error'], r.status_code)
    check('nothing was stored for it', c.get('/api/history').get_json() == {'history': []})
    r = reconcile(c, b'not a workbook', b'not a pdf')
    check('small unreadable files are a 400, not a 413', r.status_code == 400, r.status_code)
    r = c.post('/api/reconcile', data={'account_file': (io.BytesIO(COMPANY), 'a.csv'),
                                       'vendor_file': (io.BytesIO(VENDOR), '1.pdf')},
               content_type='multipart/form-data', headers=XHR)
    check('a company statement that is not Excel is a 400', r.status_code == 400 and 'Excel' in r.get_json()['error'])
    r = c.post('/api/reconcile', data={'account_file': (io.BytesIO(COMPANY), 'a.xlsx'),
                                       'vendor_file': (io.BytesIO(VENDOR), 'v.xlsx')},
               content_type='multipart/form-data', headers=XHR)
    check('a vendor statement that is not a PDF is a 400', r.status_code == 400 and 'PDF' in r.get_json()['error'])
    r = c.post('/api/reconcile', data={'account_file': (io.BytesIO(COMPANY), 'a.xlsx')},
               content_type='multipart/form-data', headers=XHR)
    check('a missing vendor statement is a 400', r.status_code == 400)
    r = reconcile(c, vendor_name='statement.pdf')
    check('no account number in the file name and several vendors is a 400 that says so',
          r.status_code == 400 and 'vendor account number' in r.get_json()['error'], r.get_json())
    r = reconcile(c, vendor_name='statement.pdf', vendor_account='00000001')
    check('the account number can be typed instead', r.status_code == 200, r.get_data(as_text=True)[:200])
    r = reconcile(c, vendor_name='00000099.pdf')
    check('an account that is not in the statement is a 400 listing the real ones',
          r.status_code == 400 and '00000002' in r.get_json()['error'])
    check('failed uploads stored nothing but the one good run', len(c.get('/api/history').get_json()['history']) == 1)


def results_suite():
    print('--- results, paging, report, history cap ---')
    c = client(4)
    r = reconcile(c).get_json()
    res = r['result']
    check('record: names, balances and a zero control check',
          res['party'] == 'Test Vendor Co.' and res['vendor_account'] == '00000001' and res['as_at'] == '2026-04-30'
          and res['balances'] == {'vendor': 8600.0, 'company': 5994.5, 'control': 0.0}, res)
    check('record: counts and category counts',
          (res['account_count'], res['vendor_count'], res['matched_count'], res['unmatched_account'],
           res['unmatched_vendor'], res['differences']) == (9, 8, 6, 3, 2, 1)
          and res['categories'] == {'A': 1, 'B': 1, 'C': 2, 'D': 1, 'E': 2}, res)
    check('the response carries no row list', 'rows' not in r)
    tok = res['id']
    p1 = c.get('/api/results/' + tok).get_json()
    check('output rows: 6 matched + 3 company-only + 2 vendor-only', p1['total'] == 11 and p1['pages'] == 1, p1['total'])
    only = c.get('/api/results/%s?q=vendor statement only' % tok).get_json()
    check('search matches the status server-side', only['matched'] == 2 and {r['category'] for r in only['rows']} == {'C', 'E'}, only)
    diff = c.get('/api/results/%s?q=amount difference' % tok).get_json()
    check('the matched pair with different amounts shows its difference',
          diff['matched'] == 1 and diff['rows'][0]['difference'] == 0.5, diff)
    dated = c.get('/api/results/%s?from=2026-04-24&to=2026-04-26' % tok).get_json()
    check('date filters apply', dated['matched'] == 3 and all('2026-04-24' <= r['date'] <= '2026-04-26' for r in dated['rows']), dated)
    r = c.get('/api/download/' + tok)
    wb = load_workbook(io.BytesIO(r.data))
    check('the Excel report downloads with both sheets',
          r.status_code == 200 and wb.sheetnames == ['Reconciliation', 'Audit Trail'], wb.sheetnames)

    big = reconcile(c, *scenario(extra=40)).get_json()['result']
    check('a larger statement still reconciles to zero', big['balances']['control'] == 0.0 and big['matched_count'] == 46, big)
    pages = [c.get('/api/results/%s?page=%d' % (big['id'], n)).get_json() for n in (1, 2, 3)]
    check('output rows are paged at 25', [len(p['rows']) for p in pages] == [25, 25, 1] and pages[0]['pages'] == 3
          and pages[0]['total'] == 51, [len(p['rows']) for p in pages])
    seen = {(r['reference'], r['status']) for p in pages for r in p['rows']}
    check('the pages cover every row once', len(seen) == 51, len(seen))
    check('page is clamped', c.get('/api/results/%s?page=99' % big['id']).get_json()['page'] == 3)

    c = client(5)
    for i in range(27):
        reconcile(c)
    hist = c.get('/api/history').get_json()['history']
    check('history is capped at 25 per company', len(hist) == 25, len(hist))
    check('older reports and rows were removed with their history rows',
          len(db.Store(ENGINE, 'vendor_reconciliation_', 5).list()) == 25)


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
    check('the Excel report downloads whole',
          r.status_code == 200 and r.data[:2] == b'PK' and 'attachment' in r.headers.get('Content-Disposition', '')
          and int(r.headers['Content-Length']) == len(r.data), r.status_code)
    check('and it is a workbook Excel can open', load_workbook(io.BytesIO(r.data)).sheetnames[0] == 'Reconciliation')


def schema_suite():
    print('--- schema ---')
    md = db.define_tables('vendor_reconciliation_')
    names = inspect(ENGINE).get_table_names()
    check('only prefixed tables are created', names and all(t.startswith('vendor_reconciliation_') for t in names), names)
    check('every table has an indexed company_id',
          all(any('company_id' in i.columns for i in t.indexes) for t in md.tables.values()))
    ddl = ''.join(str(CreateTable(t).compile(dialect=mysql.dialect())) for t in md.sorted_tables)
    ddl += ''.join(str(CreateIndex(i).compile(dialect=mysql.dialect())) for t in md.sorted_tables for i in t.indexes)
    check('DDL compiles for MariaDB/MySQL with LONGTEXT and LONGBLOB for the large columns',
          ddl.count('LONGTEXT') == 1 and ddl.count('LONGBLOB') == 1, ddl)


def main():
    engine_suite()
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
