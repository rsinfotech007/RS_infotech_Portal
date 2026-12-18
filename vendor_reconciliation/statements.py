"""Readers for the two statements that get reconciled.

company statement  Excel "Vendor account statement" exported from the company's books. One sheet can hold
                   several vendor accounts, each block with its own Opening / Closing line. Invoices are
                   negative (we owe the vendor), payments are positive.
vendor statement   PDF ledger sent by the vendor ("Posting Date / Document / Description / Debit / Credit /
                   Running Balance"). A debit raises what the company owes the vendor.

Both readers return the same shape. Every entry carries `payable`: the signed change in what the company
owes the vendor (positive = owes more), so the two sides can be compared directly. Amounts are Decimal.
Both readers check their own arithmetic (opening + entries = closing) and raise ValueError if it does not
hold, because a misread layout must never produce a quietly wrong reconciliation.
"""
import io
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal

CENT = Decimal('0.01')
AMOUNT_RE = re.compile(r'^\d{1,3}(?:,\d{2,3})*\.\d{2}$|^\d+\.\d{2}$')
PDF_DATE_RE = re.compile(r'^\d{2}/\d{2}/\d{4}$')


def money(value):
    """Decimal rounded to paise from a float, int, Decimal or '1,234.50' text."""
    if value is None or value == '':
        return Decimal('0.00')
    if isinstance(value, str):
        value = value.replace(',', '').strip()
    return Decimal(str(value)).quantize(CENT, ROUND_HALF_UP)


def digits(account):
    """'00000027' and '27' are the same vendor account."""
    return re.sub(r'\D', '', str(account or '')).lstrip('0')


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    return value if isinstance(value, date) else None


# ----------------------------------------------------------------------------------- company (Excel)

def _after_label(row, labels):
    """Text of the first non-empty cell after a cell whose text is one of `labels`."""
    for i, cell in enumerate(labels):
        if cell:
            return next((str(c).strip() for c in row[i + 1:] if c not in (None, '')), '')
    return ''


def _company_blocks(raw):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        ws.reset_dimensions()  # some exporters record a wrong sheet size
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    finally:
        wb.close()
    company, blocks, block, cols = None, [], None, None
    for row in rows:
        texts = [c.strip().lower() if isinstance(c, str) else '' for c in row]
        first = next((c.strip() for c in row if isinstance(c, str) and c.strip()), '')
        if block is None and company is None and first and 'statement' not in first.lower() \
                and not first.startswith('Page') and not re.match(r'\d{2}-\d{2}-\d{4}', first):
            company = first
        name = [t if t.startswith('name') and t.rstrip().endswith(':') else '' for t in texts]
        account = [t if t.startswith('vendor account') else '' for t in texts]
        if any(name):
            block, cols = {'name': _after_label(row, name), 'account': None, 'entries': []}, None
            blocks.append(block)
        elif any(account) and block is not None:
            block['account'] = _after_label(row, account)
        elif block is not None and 'date' in texts and 'voucher' in texts and 'amount' in texts:
            cols = {k: texts.index(k) for k in ('date', 'voucher', 'invoice', 'description', 'amount') if k in texts}
        elif block is not None and cols is not None:
            get = lambda k: row[cols[k]] if k in cols and cols[k] < len(row) else None
            when, description = _as_date(get('date')), str(get('description') or '').strip()
            if when is None or get('amount') in (None, ''):
                continue
            if description.lower() == 'opening':
                block['opening'], block['from'] = money(get('amount')), when
            elif description.lower() == 'closing':
                block['closing'], block['to'] = money(get('amount')), when
            elif 'closing' not in block:
                amount = money(get('amount'))
                block['entries'].append({'date': when, 'voucher': str(get('voucher') or '').strip(),
                                         'invoice': str(get('invoice') or '').strip(),
                                         'description': description, 'amount': amount, 'payable': -amount})
    return company, [b for b in blocks if b['account'] and 'opening' in b and 'closing' in b]


def parse_company_statement(raw, account=None):
    """The vendor block for `account` (picked automatically when the sheet has only one vendor)."""
    company, blocks = _company_blocks(raw)
    if not blocks:
        raise ValueError('No vendor account with an Opening and Closing line was found in the company statement.')
    if account:
        found = [b for b in blocks if digits(b['account']) == digits(account)]
        if not found:
            raise ValueError('Vendor account %s is not in the company statement (it has: %s).' % (
                account, ', '.join('%s %s' % (b['account'], b['name']) for b in blocks)))
        block = found[0]
    elif len(blocks) == 1:
        block = blocks[0]
    else:
        raise ValueError('The company statement has %d vendor accounts; give the vendor account number '
                         '(it is the vendor PDF file name).' % len(blocks))
    total = block['opening'] + sum((e['amount'] for e in block['entries']), Decimal('0.00'))
    if total != block['closing']:
        raise ValueError('Company statement for %s does not add up: opening %s + entries = %s, closing says %s.' % (
            block['account'], block['opening'], total, block['closing']))
    return {'company': company or 'Company', 'party': block['name'], 'account': block['account'],
            'from': block['from'], 'to': block['to'], 'opening': -block['opening'],
            'closing': -block['closing'], 'entries': block['entries']}


# ------------------------------------------------------------------------------------- vendor (PDF)

def _lines(page):
    """Words of a page grouped into lines (top to bottom), each line sorted left to right."""
    words = sorted(page.extract_words(), key=lambda w: (w['top'], w['x0']))
    lines = []
    for w in words:
        if lines and abs(lines[-1]['top'] - w['top']) < 3:
            lines[-1]['words'].append(w)
        else:
            lines.append({'top': w['top'], 'words': [w]})
    for line in lines:
        line['words'].sort(key=lambda w: w['x0'])
    return lines


def _signed_balance(words):
    """(Decimal, words before it) for a trailing '1,234.56 Dr|Cr'; Dr is positive (company owes)."""
    for i in range(len(words) - 1, 0, -1):
        if words[i]['text'] in ('Dr', 'Cr') and AMOUNT_RE.match(words[i - 1]['text']):
            value = money(words[i - 1]['text'])
            return (value if words[i]['text'] == 'Dr' else -value), words[:i - 1]
    return None, words


def parse_vendor_pdf(raw):
    import pdfplumber
    entries, opening, closing, header, period, cur = [], None, None, [], None, None
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        for page in pdf.pages:
            body = False
            for line in _lines(page):
                words = line['words']
                text = ' '.join(w['text'] for w in words)
                if not body:  # page header: vendor name, company name, period, column titles
                    m = re.search(r'Ledger from (\d{2}-\w{3}-\d{2}) to (\d{2}-\w{3}-\d{2})', text)
                    if m and period is None:
                        period = tuple(datetime.strptime(x, '%d-%b-%y').date() for x in m.groups())
                    elif not m and not text.startswith(('Posting', 'Type/No')) and len(header) < 3 and page is pdf.pages[0]:
                        header.append(text)
                    body = text.startswith('Type/No')
                    continue
                if text.startswith(('Page No', 'GOODLUCK')) or line['top'] > page.height - 45:
                    continue
                if text.startswith('Opening Balance'):
                    opening, cur = _signed_balance(words)[0], None
                elif text.startswith('Closing Balance'):
                    amounts = [money(w['text']) for w in words if AMOUNT_RE.match(w['text'])]
                    closing, cur = {'debit': amounts[0], 'credit': amounts[1], 'balance': _signed_balance(words)[0]}, None
                elif PDF_DATE_RE.match(words[0]['text']) and words[0]['x0'] < 60:
                    balance, rest = _signed_balance(words)
                    amounts = [w for w in rest[1:] if AMOUNT_RE.match(w['text'])]
                    if balance is None or len(amounts) != 1:
                        raise ValueError('Vendor PDF: could not read the amounts on the line "%s".' % text)
                    others = [w for w in rest[1:] if not AMOUNT_RE.match(w['text'])]
                    cur = {'date': datetime.strptime(words[0]['text'], '%d/%m/%Y').date(),
                           'doc_type': ' '.join(w['text'] for w in others if w['x0'] < 140),
                           'description': ' '.join(w['text'] for w in others if w['x0'] >= 140),
                           'doc_no': '', 'narration': '', 'amount': money(amounts[0]['text']), 'balance': balance}
                    entries.append(cur)
                elif cur is not None:  # continuation: document number first, then the narration
                    ref = [w for w in words if 60 <= w['x0'] < 140]
                    if not cur['doc_no'] and ref:
                        cur['doc_no'] = ref[0]['text']
                        words = [w for w in words if w is not ref[0]]
                    cur['narration'] = (cur['narration'] + ' ' + ' '.join(w['text'] for w in words)).strip()
    if opening is None or closing is None or not entries:
        raise ValueError('Vendor PDF: no Opening Balance, Closing Balance or transactions found - '
                         'is this the vendor ledger?')
    prev = opening
    for e in entries:  # the running balance says whether the amount was a debit or a credit
        change = e['balance'] - prev
        if change == e['amount']:
            e['debit'], e['credit'] = e['amount'], Decimal('0.00')
        elif change == -e['amount']:
            e['debit'], e['credit'] = Decimal('0.00'), e['amount']
        else:
            raise ValueError('Vendor PDF does not add up at %s %s: the balance moved by %s but the line shows %s.' % (
                e['date'], e['doc_no'], change, e['amount']))
        e['payable'] = e['debit'] - e['credit']
        prev = e['balance']
    if sum(e['debit'] for e in entries) != closing['debit'] or sum(e['credit'] for e in entries) != closing['credit'] \
            or prev != closing['balance']:
        raise ValueError('Vendor PDF totals do not match its Closing Balance line.')
    return {'party': header[0] if header else '', 'company': header[-1] if len(header) > 1 else '',
            'from': period[0] if period else None, 'to': period[1] if period else entries[-1]['date'],
            'opening': opening, 'closing': closing['balance'], 'entries': entries}
