"""Reconcile the company's account statement against the vendor's ledger and build the Excel report.

Everything is expressed as `payable`: the change in what the company owes the vendor (positive = owes more).
The vendor's closing balance and the company's balance differ by exactly the sum of the reconciling items,
so the report can end with a control check that must be zero: if parsing or matching went wrong it is not.

Matching, in order (each entry is used once):
  1. reference    company invoice no. = vendor document no., or a company voucher (DN..., INV...) named
                  in the vendor's narration
  2. amount       same kind of entry, identical amount, nearest date within a few days
  3. rounding     same kind of entry, amounts within Rs 1, nearest date
Matched entries whose amounts differ are category D.
Categories: A payments in the company books not in the vendor's; B debit/credit notes not matched;
C invoices not matched; D amount differences; E everything else (opening difference, TDS, payments only the
vendor shows, company entries posted after the vendor's ledger ends).
"""
import io
import re
from collections import defaultdict
from decimal import Decimal

ZERO = Decimal('0.00')
ROUNDING_LIMIT = Decimal('1.00')
WINDOW_DAYS = {'payment': 10, 'note': 45, 'invoice': 31, 'tds': 10}
VOUCHER_IN_TEXT = re.compile(r'(?:DN|INV|JMP)\d{7,}')
COMPANY_CAT = {'payment': 'A', 'note': 'B', 'invoice': 'C'}
VENDOR_CAT = {'invoice': 'C', 'note': 'B', 'payment': 'E', 'tds': 'E'}
KIND_NAME = {'payment': 'Payment', 'note': 'Note', 'invoice': 'Invoice', 'tds': 'TDS'}


def _norm(text):
    return re.sub(r'[^A-Z0-9]', '', str(text or '').upper())


def _sign(x):
    return (x > 0) - (x < 0)


def _fmt(x):
    return '{:,.2f}'.format(x)


def _company_kind(e):
    if e['payable'] > 0:
        return 'invoice'
    v = e['voucher'].upper()
    if v.startswith('JMP') or (not e['invoice'] and not v.startswith('DN')):
        return 'payment'
    return 'note'


def _vendor_kind(e):
    if e['payable'] > 0:
        return 'invoice'
    if 'TDS' in (e['doc_type'] + ' ' + e['description']).upper():
        return 'tds'
    return 'note' if e['doc_type'].upper().startswith('CREDIT MEMO') else 'payment'


def _entries(company, vendor):
    cl = []
    for e in company['entries']:
        ref = e['voucher'] if e['voucher'].upper().startswith('DN') or not e['invoice'] else e['invoice']
        cl.append(dict(e, kind=_company_kind(e), ref=ref, keys={k for k in (_norm(e['invoice']), _norm(e['voucher'])) if k}))
    vl = []
    for e in vendor['entries']:
        named = set(VOUCHER_IN_TEXT.findall(_norm(e['narration'] + e['description'])))
        vl.append(dict(e, kind=_vendor_kind(e), keys=({_norm(e['doc_no'])} | named) - {''}))
    return cl, vl


def _pair(cl, vl, free_c, free_v):
    """[(company index, vendor index)] following the three passes described above."""
    pairs = []
    by_key = defaultdict(list)
    for i in free_c:
        for k in cl[i]['keys']:
            by_key[k].append(i)
    for j in sorted(free_v):
        cands = [i for k in vl[j]['keys'] for i in by_key.get(k, ())
                 if i in free_c and _sign(cl[i]['payable']) == _sign(vl[j]['payable'])]
        if cands:
            i = min(cands, key=lambda i: abs(cl[i]['payable'] - vl[j]['payable']))
            pairs.append((i, j))
            free_c.discard(i)
            free_v.discard(j)
    for tolerance in (ZERO, ROUNDING_LIMIT):
        cands = sorted(
            (abs(cl[i]['payable'] - vl[j]['payable']), abs((cl[i]['date'] - vl[j]['date']).days), i, j)
            for i in free_c for j in free_v
            if cl[i]['kind'] == vl[j]['kind'] and _sign(cl[i]['payable']) == _sign(vl[j]['payable'])
            and abs(cl[i]['payable'] - vl[j]['payable']) <= tolerance
            and abs((cl[i]['date'] - vl[j]['date']).days) <= WINDOW_DAYS[vl[j]['kind']])
        for _, _, i, j in cands:
            if i in free_c and j in free_v:
                pairs.append((i, j))
                free_c.discard(i)
                free_v.discard(j)
    return pairs


def reconcile(company, vendor, as_at=None):
    """company / vendor: results of statements.parse_*; as_at: date the company's books are taken at
    (default and minimum: the vendor ledger's end date)."""
    cname, vname = company['company'], vendor['party'] or company['party']
    short_c = cname.split()[0]
    cutoff = vendor['to']
    as_at = max(as_at, cutoff) if as_at else cutoff
    cl, vl = _entries(company, vendor)
    in_scope = [i for i, e in enumerate(cl) if e['date'] <= as_at]
    free_c, free_v = set(in_scope), set(range(len(vl)))
    pairs = _pair(cl, vl, free_c, free_v)
    items = []

    def add(cat, when, ref, particulars, amount, label):
        items.append({'cat': cat, 'date': when, 'ref': ref, 'particulars': particulars, 'amount': amount, 'label': label})

    gap = vendor['opening'] - company['opening']
    if gap:
        add('E', company['from'] or vendor['from'], 'OPENING',
            '%s opening %s vs %s %s' % (vname, _fmt(vendor['opening']), short_c, _fmt(company['opening'])),
            gap, 'Opening balance difference')
    for i, j in pairs:
        c, v = cl[i], vl[j]
        if c['payable'] != v['payable']:
            add('D', c['date'], v['doc_no'] or c['ref'],
                'Party %s vs %s %s' % (_fmt(abs(v['payable'])), short_c, _fmt(abs(c['payable']))),
                v['payable'] - c['payable'], 'Amount difference')
    for i in sorted(free_c, key=lambda i: cl[i]['date']):
        c = cl[i]
        late = c['date'] > cutoff
        what = c['description'] if c['kind'] != 'payment' and c['description'] else KIND_NAME[c['kind']]
        add('E' if late else COMPANY_CAT[c['kind']], c['date'], c['ref'] or c['voucher'], what, -c['payable'],
            '%s posted in %s on %s, after the vendor ledger ends' % (c['voucher'], short_c, c['date'].strftime('%d-%b-%Y'))
            if late else '%s in %s not in vendor ledger' % (c['ref'] or c['voucher'], short_c))
    for j in sorted(free_v, key=lambda j: vl[j]['date']):
        v = vl[j]
        add(VENDOR_CAT[v['kind']], v['date'], v['doc_no'], ' '.join(x for x in (v['doc_type'], v['description']) if x),
            v['payable'], '%s in vendor ledger not in %s' % (v['doc_no'], short_c))

    balance_c = company['opening'] + sum((cl[i]['payable'] for i in in_scope), ZERO)
    explained = sum((it['amount'] for it in items), ZERO)
    return {
        'company': cname, 'party': vname, 'account': company['account'], 'as_at': as_at, 'cutoff': cutoff,
        'balance_vendor': vendor['closing'], 'balance_company': balance_c,
        'control': vendor['closing'] - explained - balance_c, 'items': items, 'short_company': short_c,
        'ignored_after': [e for e in cl if e['date'] > as_at],
        'counts': {'company': len(in_scope), 'vendor': len(vl), 'matched': len(pairs),
                   'unmatched_company': len(free_c), 'unmatched_vendor': len(free_v)},
        'rows': _rows(cl, vl, pairs, free_c, free_v, cutoff),
    }


def _rows(cl, vl, pairs, free_c, free_v, cutoff):
    """One display row per matched pair / unmatched entry (the dashboard's transaction table)."""
    out = []
    for i, j in pairs:
        c, v = cl[i], vl[j]
        diff = abs(c['payable']) - abs(v['payable'])
        out.append({'date': c['date'].isoformat(), 'reference': v['doc_no'] or c['ref'],
                    'particulars': c['description'] or ' '.join(x for x in (v['doc_type'], v['description']) if x),
                    'account_amount': float(abs(c['payable'])), 'vendor_amount': float(abs(v['payable'])),
                    'difference': float(diff), 'status': 'Amount Difference' if diff else 'Matched',
                    'category': 'D' if diff else '-'})
    for i in free_c:
        c = cl[i]
        late = c['date'] > cutoff
        out.append({'date': c['date'].isoformat(), 'reference': c['ref'] or c['voucher'],
                    'particulars': c['description'] or c['voucher'], 'account_amount': float(abs(c['payable'])),
                    'vendor_amount': None, 'difference': None,
                    'status': 'Posted After Vendor Ledger' if late else 'Company Ledger Only',
                    'category': 'E' if late else COMPANY_CAT[c['kind']]})
    for j in free_v:
        v = vl[j]
        out.append({'date': v['date'].isoformat(), 'reference': v['doc_no'],
                    'particulars': ' '.join(x for x in (v['doc_type'], v['description']) if x),
                    'account_amount': None, 'vendor_amount': float(abs(v['payable'])), 'difference': None,
                    'status': 'Vendor Statement Only', 'category': VENDOR_CAT[v['kind']]})
    out.sort(key=lambda r: r['date'], reverse=True)
    return out


# ------------------------------------------------------------------------------------------- report

BLUE, LIGHT, GREY = '005B9A', 'D9EAF7', 'E7E6E6'
MONEY = '\\₹\\ #,##0.00;[Red]\\(\\₹\\ #,##0.00\\)'
SECTIONS = [
    ('A', 'Payments in {c} not in {p}'),
    ('B', 'Debit / credit notes not matched'),
    ('C', 'Invoices not matched'),
    ('D', 'Amount differences on matched references'),
    ('E', 'Additional items found on review'),
]


def _bridge_lines(data):
    """[(label, effect)]: effect > 0 is taken off the vendor's balance (Less), < 0 is added back (Add)."""
    c, p = data['short_company'], data['party']
    by = defaultdict(list)
    for it in data['items']:
        by[it['cat']].append(it)
    summary = {'A': 'Payments in %s not in %s' % (c, p), 'B': 'Debit / credit notes not matched',
               'C': 'Invoices not matched', 'D': 'Net decimal / amount differences',
               'E': 'Additional items found on review'}
    lines = []
    for cat in 'ABCDE':
        group = by.get(cat, [])
        if cat == 'E':  # the opening-balance difference always gets its own line, as in the reference workbook
            lines += [(it['label'], it['amount']) for it in group if it['ref'] == 'OPENING']
            group = [it for it in group if it['ref'] != 'OPENING']
        if cat in 'BCE' and len(group) <= 5:  # a few items: one line each, as in the reference workbook
            lines += [(it['label'], it['amount']) for it in group]
        elif group:
            lines.append(('%s (%d)' % (summary[cat], len(group)), sum((it['amount'] for it in group), ZERO)))
    return [(label, amount) for label, amount in lines if amount]


def make_report(data):
    """Same two-sheet layout as the reference workbook: balance bridge, sections A-E, Audit Trail."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws, audit = wb.active, wb.create_sheet('Audit Trail')
    ws.title = 'Reconciliation'
    fill = lambda rgb: PatternFill('solid', fgColor=rgb)
    c, p = data['short_company'], data['party']

    def band(row, text, rgb=BLUE, font_color='FFFFFF', value=None):
        ws.merge_cells('B%d:F%d' % (row, row))
        ws.cell(row, 2, text).font = Font(bold=True, color=font_color)
        for col in range(2, 8):
            ws.cell(row, col).fill = fill(rgb)
        if value is not None:
            ws.cell(row, 7, value).number_format = MONEY
            ws.cell(row, 7).font = Font(bold=True, color=font_color)

    ws.merge_cells('B2:G2')
    ws['B2'] = 'ACCOUNT RECONCILIATION'
    ws['B2'].font, ws['B2'].fill = Font(bold=True, size=16, color='FFFFFF'), fill(BLUE)
    ws.merge_cells('B3:G3')
    ws['B3'] = '%s vs %s as at %s' % (data['company'], p, data['as_at'].strftime('%d %B %Y'))
    ws['B3'].font, ws['B3'].fill = Font(bold=True), fill(LIGHT)

    row = first = 5
    band(row, 'Balance as per %s ledger (available to %s)' % (p, data['cutoff'].strftime('%d-%b-%Y')),
         value=data['balance_vendor'])
    less, add = [], []
    for label, amount in _bridge_lines(data):
        row += 1
        ws.cell(row, 2, ('Less: ' if amount > 0 else 'Add: ') + label).font = Font(bold=True)
        ws.cell(row, 7, abs(amount)).number_format = MONEY
        (less if amount > 0 else add).append(row)
    row += 1
    band(row, 'Balance as per %s books of account' % c, value=data['balance_company'])
    books = row
    row += 2
    band(row, 'Control check', GREY, '000000',
         '=G%d%s%s-G%d' % (first, ''.join('-G%d' % r for r in less), ''.join('+G%d' % r for r in add), books))
    if data['ignored_after']:
        row += 1
        ws.cell(row, 2, '%d %s entries dated after %s are outside this reconciliation.' % (
            len(data['ignored_after']), c, data['as_at'].strftime('%d-%b-%Y'))).font = Font(italic=True, color='808080')

    audit.append(['Source', 'Date', 'Reference', 'Category', 'Particulars', 'Amount'])
    for col in range(1, 7):
        audit.cell(1, col).font, audit.cell(1, col).fill = Font(bold=True, color='FFFFFF'), fill(BLUE)
    row += 2
    for cat, title in SECTIONS:
        band(row, '%s. %s' % (cat, title.format(c=c, p=p)))
        row += 1
        for col, head in ((2, 'Date'), (3, 'Reference'), (4, 'Particulars'), (7, 'Amount')):
            ws.cell(row, col, head)
        for col in range(2, 8):
            ws.cell(row, col).fill, ws.cell(row, col).font = fill(LIGHT), Font(bold=True)
        start = row + 1
        for it in (i for i in data['items'] if i['cat'] == cat):
            row += 1
            ws.cell(row, 2, it['date']).number_format = 'dd\\-mmm\\-yyyy'
            ws.cell(row, 3, it['ref'])
            ws.cell(row, 4, it['particulars']).alignment = Alignment(wrap_text=True, vertical='top')
            ws.cell(row, 7, it['amount']).number_format = MONEY
            audit.append(['Compared ledgers', it['date'], it['ref'], cat, it['particulars'], it['amount']])
        row += 1
        band(row, 'Total', GREY, '000000', '=SUM(G%d:G%d)' % (start, row - 1) if row > start else 0)
        row += 2
    for col, width in {'A': 3, 'B': 17, 'C': 24, 'D': 56, 'E': 8, 'F': 8, 'G': 20}.items():
        ws.column_dimensions[col].width = width
    ws.freeze_panes, ws.sheet_view.showGridLines = 'B5', False
    for col, width in {'A': 18, 'B': 14, 'C': 24, 'D': 10, 'E': 56, 'F': 18}.items():
        audit.column_dimensions[col].width = width
    audit.freeze_panes, audit.sheet_view.showGridLines = 'A2', False
    audit.auto_filter.ref = 'A1:F%d' % max(audit.max_row, 2)
    for r in audit.iter_rows(min_row=2):
        r[1].number_format, r[5].number_format = 'dd\\-mmm\\-yyyy', MONEY
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return out
