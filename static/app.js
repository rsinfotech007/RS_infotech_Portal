const CURRENCY = '₹';
const main = document.getElementById('main');
const BELTS = await (await fetch('static/belts.json')).json(); // lowest to highest
const PAGE_SIZE = 25;
const message = document.getElementById('message');

// ---------- helpers ----------

// Children go in as text nodes, so a student's name can never run as HTML.
function h(tag, props, ...children) {
  const el = Object.assign(document.createElement(tag), props);
  for (const [k, v] of Object.entries(props ?? {})) if (k.includes('-')) el.setAttribute(k, v);
  el.append(...children.flat().filter(c => c != null && c !== false));
  return el;
}

async function api(method, path, body) {
  let res;
  try {
    res = await fetch('api/' + path, {
      method, headers: { 'Content-Type': 'application/json' }, body: method === 'GET' ? undefined : JSON.stringify(body ?? {}),
    });
  } catch { throw new Error('Could not reach the server. Check your connection and try again.'); }
  // The portal answers with a web page, not JSON, when the session has ended or the app is down.
  if (!res.headers.get('content-type')?.includes('json')) {
    throw new Error(res.redirected ? 'You have been signed out. Reload this page to sign in again.'
      : 'Something went wrong. Nothing was saved. Try again in a few minutes.');
  }
  const data = await res.json();
  if (!res.ok) throw new Error(data.error);
  return data;
}

let messageTimer;
function say(text) {
  message.textContent = text;
  clearTimeout(messageTimer);
  messageTimer = setTimeout(() => { message.textContent = ''; }, 6000);
}

// Runs a change with its button disabled, so a double click cannot save twice.
async function change(button, action, done) {
  button.disabled = true;
  try {
    await action();
    if (done) { await render(); say(done); }
  } catch (e) { say(e.message); }
  button.disabled = false;
}

const pad = n => String(n).padStart(2, '0');
function today() {
  const d = new Date();
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
const showDate = s => new Date(s + 'T00:00').toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
const showMonth = s => new Date(s + '-01T00:00').toLocaleDateString('en-GB', { month: 'short', year: 'numeric' });
const money = n => CURRENCY + n.toLocaleString('en-IN');
const rank = name => BELTS.findIndex(b => b.name === name);
const byId = list => new Map(list.map(s => [s.id, s]));

function belt(name) {
  const swatch = h('i', { className: name === 'Black' ? 'dark' : '' });
  swatch.style.background = BELTS[rank(name)]?.color;
  return h('span', { className: 'belt' }, swatch, name);
}
const button = (text, onclick, props) => h('button', { type: 'button', onclick, ...props }, text);
const options = (values, selected) => values.map(v => h('option', { value: v, selected: v === selected }, v));
const field = (text, input, className = '') => h('label', { className }, text, input);

let pageAt = {}; // page number of each long table, by its headings

function table(heads, rows, empty) {
  if (!rows.length) return h('p', { className: 'empty' }, empty);
  // Narrow screens stack each row and show these labels in place of the header.
  for (const r of rows) [...r.cells].forEach((c, i) => { if (i && heads[i]) c.dataset.label = heads[i]; });
  const key = heads.join();
  const last = Math.ceil(rows.length / PAGE_SIZE) - 1;
  const tbody = h('tbody');
  const where = h('span', { role: 'status' });
  const go = step => {
    const at = pageAt[key] = Math.min(Math.max((pageAt[key] ?? 0) + step, 0), last);
    tbody.replaceChildren(...rows.slice(at * PAGE_SIZE, (at + 1) * PAGE_SIZE));
    where.textContent = `Page ${at + 1} of ${last + 1}`;
    back.disabled = at === 0;
    next.disabled = at === last;
  };
  const back = button('Previous', () => go(-1));
  const next = button('Next', () => go(1));
  go(0);
  return h('div', null,
    h('div', { className: 'scroll' }, h('table', null,
      h('thead', null, h('tr', null, heads.map(t => h('th', { scope: 'col' }, t)))), tbody)),
    last > 0 && h('div', { className: 'pager', role: 'group', 'aria-label': 'Table pages' }, back, where, next));
}
const row = (...cells) => h('tr', null, cells.map(c => c instanceof HTMLTableCellElement ? c : h('td', null, c)));
const actions = (...buttons) => h('td', { className: 'actions' }, buttons);
const num = text => h('span', { className: 'num' }, text);

// ---------- pages ----------

async function dashboard() {
  const day = today();
  const [students, exams, attendance] = await Promise.all([
    api('GET', 'students'), api('GET', 'exams'), api('GET', 'attendance?date=' + day),
  ]);
  const active = students.filter(s => s.active);
  const activeIds = byId(active);
  const unpaid = active.filter(s => s.unpaid.length).sort((a, b) => b.unpaid.length - a.unpaid.length);
  const open = exams.filter(e => !e.result && e.active);
  const upcoming = open.filter(e => e.date >= day);
  const present = attendance.marks.filter(m => m.status === 'present' && activeIds.has(m.student_id)).length;
  const counts = BELTS.map(b => active.filter(s => s.belt === b.name).length);
  const most = Math.max(1, ...counts);
  const tile = (value, label, href) => h('li', { className: 'tile' }, h('a', { href }, h('b', null, String(value)), h('span', null, label)));

  return [
    h('h1', null, 'Dashboard'),
    h('ul', { className: 'tiles' },
      tile(active.length, 'Students', '#registration'),
      tile(present, 'Present today', '#attendance'),
      tile(unpaid.length, 'With unpaid fees', '#fees'),
      tile(upcoming.length, 'Upcoming exams', '#promotion')),
    h('div', { className: 'columns' },
      h('section', null, h('h2', null, 'Fees not paid'),
        table(['Student', 'Belt', 'Unpaid months'],
          unpaid.map(s => row(s.name, belt(s.belt), monthList(s.unpaid))),
          active.length ? 'Everyone has paid.' : 'No students yet. Add the first one under Student Registration.')),
      h('div', null,
        h('section', null, h('h2', null, 'Exams'),
          table(['Student', 'For belt', 'Date'],
            open.map(e => row(e.name, belt(e.to_belt), e.date < day
              ? h('span', { className: 'tag solid' }, 'Result needed') : num(showDate(e.date)))),
            'No exams scheduled.')),
        h('section', null, h('h2', null, 'Students by belt'),
          h('ul', { className: 'rack' }, BELTS.map((b, i) => {
            const bar = h('div', { className: counts[i] ? 'bar' : 'bar none' });
            if (counts[i]) Object.assign(bar.style, { background: b.color, width: `${counts[i] / most * 100}%` });
            return h('li', null, b.name, bar, num(String(counts[i])));
          }))))),
  ];
}
const monthList = months => months.length > 3
  ? `${months.length} months, since ${showMonth(months[0])}` : months.map(showMonth).join(', ');

let editing = null; // id of the student in the registration form
let search = '';

async function registration() {
  const students = await api('GET', 'students');
  const current = students.find(s => s.id === editing);
  const ageOut = h('input', { readOnly: true, tabIndex: -1, value: current?.age ?? '' });
  const form = h('form', { className: 'fields' },
    field('Full name', h('input', { name: 'name', required: true, maxLength: 100, autocomplete: 'off', value: current?.name ?? '' }), 'wide'),
    field('Date of birth', h('input', {
      name: 'dob', type: 'date', required: true, max: today(), value: current?.dob ?? '',
      oninput: e => {
        const dob = e.target.value, now = today();
        const age = now.slice(0, 4) - dob.slice(0, 4) - (now.slice(5) < dob.slice(5) ? 1 : 0);
        ageOut.value = dob && age >= 0 && age <= 100 ? age : '';
      },
    })),
    field('Age', ageOut, 'age'),
    field('Gender', h('select', { name: 'gender', required: true }, h('option', { value: '' }, 'Choose'), options(['Female', 'Male', 'Other'], current?.gender))),
    field('Belt', h('select', { name: 'belt', required: true }, options(BELTS.map(b => b.name), current?.belt ?? BELTS[0].name))),
    field('Fees start from', h('input', {
      name: 'fees_from', type: 'month', required: true, pattern: '\\d{4}-\\d{2}', placeholder: 'YYYY-MM', value: current?.fees_from ?? today().slice(0, 7),
    })),
    h('button', { className: 'primary' }, current ? 'Save changes' : 'Add student'),
    current && button('Cancel', () => { editing = null; render(); }),
    h('p', { className: 'hint' }, 'Months before “Fees start from” are never counted as unpaid.'));
  form.querySelector('.age').style.width = '70px';
  form.onsubmit = e => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    change(form.querySelector('.primary'), async () => {
      if (current) await api('PUT', 'students/' + current.id, Object.fromEntries(Object.entries(body).filter(([k, v]) => v !== current[k])));
      else await api('POST', 'students', body);
      editing = null;
    }, current ? `Saved ${body.name}.` : `Added ${body.name}.`);
  };

  const edit = async s => { editing = s.id; await render(); main.querySelector('[name=name]').focus(); };
  const setActive = (s, active, btn) => change(btn, async () => {
    await api('PUT', 'students/' + s.id, { active });
    if (active) editing = s.id;
  }, active
    ? `${s.name} is back. If months away should not count as unpaid, change “Fees start from”.`
    : `${s.name} is marked as left. Their records are kept.`);

  const list = h('div');
  const draw = () => {
    const found = students.filter(s => s.name.toLowerCase().includes(search.trim().toLowerCase()))
      .sort((a, b) => b.active - a.active);
    list.replaceChildren(table(['Name', 'Age', 'Gender', 'Belt', 'Fees', ''],
      found.map(s => row(s.name, num(String(s.age)), s.gender, belt(s.belt),
        !s.active ? h('span', { className: 'muted' }, 'Left')
          : s.unpaid.length ? h('span', { className: 'tag solid' }, 'Unpaid') : h('span', { className: 'tag' }, 'Paid'),
        actions(
          button('Edit', () => edit(s), { 'aria-label': `Edit ${s.name}` }),
          s.active
            ? button('Mark as left', e => {
              if (!s.unpaid.length || confirm(`${s.name} has unpaid fees: ${monthList(s.unpaid)}. Once marked as left, these stop showing as unpaid. Continue?`))
                setActive(s, 0, e.target);
            }, { 'aria-label': `Mark ${s.name} as left` })
            : button('Rejoin', e => setActive(s, 1, e.target), { 'aria-label': `Rejoin ${s.name}` })))),
      students.length ? 'No student matches that name.' : 'No students yet. Fill in the form above to add the first one.'));
  };
  draw();

  return [
    h('h1', null, 'Student Registration'),
    h('h2', null, current ? `Edit ${current.name}` : 'New student'), form,
    h('h2', null, 'Students'),
    h('div', { className: 'toolbar' }, field('Search by name', h('input', { type: 'search', value: search, oninput: e => { search = e.target.value; pageAt = {}; draw(); } }))),
    list,
  ];
}

let attendanceDate = null;

async function attendance() {
  const date = attendanceDate ?? today();
  const [students, data] = await Promise.all([api('GET', 'students'), api('GET', 'attendance?date=' + date)]);
  const marks = new Map(data.marks.map(m => [m.student_id, m.status]));
  const month = new Map(data.month.map(m => [m.student_id, m]));
  const listed = students.filter(s => s.active || marks.has(s.id));
  const summary = h('p', { role: 'status' });
  const summarise = () => {
    const values = listed.map(s => marks.get(s.id));
    const count = v => values.filter(x => x === v).length;
    summary.textContent = `${count('present')} present, ${count('absent')} absent, ${count(undefined)} not marked`;
  };
  summarise();

  const rows = listed.map(s => {
    const tally = month.get(s.id) ?? { present: 0, total: 0 };
    const tallyOut = num('');
    const buttons = ['present', 'absent'].map(status => button(status === 'present' ? 'Present' : 'Absent', e => change(e.target, async () => {
      const before = marks.get(s.id);
      const next = before === status ? null : status; // clicking the chosen one again clears it
      await api('POST', 'attendance', { student_id: s.id, date, status: next });
      tally.present += (next === 'present') - (before === 'present');
      tally.total += (next !== null) - (before !== undefined);
      if (next) marks.set(s.id, next); else marks.delete(s.id);
      update();
    }), { 'aria-label': `${s.name}: ${status}` }));
    const update = () => {
      buttons[0].setAttribute('aria-pressed', marks.get(s.id) === 'present');
      buttons[1].setAttribute('aria-pressed', marks.get(s.id) === 'absent');
      tallyOut.textContent = tally.total ? `${tally.present} of ${tally.total}` : '–';
      summarise();
    };
    update();
    return row(s.name, belt(s.belt), h('div', { className: 'choice' }, buttons), tallyOut);
  });

  return [
    h('h1', null, 'Attendance'),
    h('div', { className: 'toolbar' },
      field('Date', h('input', { type: 'date', value: date, max: today(), onchange: e => { attendanceDate = e.target.value || null; pageAt = {}; render(); } })), summary),
    table(['Student', 'Belt', 'Attendance', `Present in ${showMonth(date.slice(0, 7))}`], rows, 'No students yet. Add them under Student Registration.'),
  ];
}

let feesMonth = null;
let feesFilter = 'All';

async function fees() {
  const month = feesMonth ?? today().slice(0, 7);
  const [students, payments] = await Promise.all([api('GET', 'students'), api('GET', 'payments?month=' + month)]);
  const paid = new Map(payments.paid.map(p => [p.student_id, p]));
  const due = students.filter(s => paid.has(s.id) || (s.active && s.fees_from <= month));
  const shown = due.filter(s => feesFilter === 'All' || paid.has(s.id) === (feesFilter === 'Paid'));
  const total = [...paid.values()].reduce((sum, p) => sum + p.amount, 0);

  const rows = shown.map(s => {
    const p = paid.get(s.id);
    const others = s.unpaid.filter(m => m !== month);
    const alsoDue = others.length ? monthList(others) : '–';
    if (p) {
      return row(s.name, belt(s.belt), h('span', { className: 'tag' }, 'Paid'), num(`${money(p.amount)} on ${showDate(p.paid_on)}`), alsoDue,
        actions(button('Undo', e => {
          if (confirm(`Remove ${s.name}'s ${money(p.amount)} payment for ${showMonth(month)}?`))
            change(e.target, () => api('DELETE', 'payments/' + p.id), `Payment removed for ${s.name}.`);
        }, { 'aria-label': `Undo payment for ${s.name}` })));
    }
    // Suggest what this student last paid, or else the latest amount anyone paid.
    const last = payments.last.find(x => x.student_id === s.id) ?? payments.last[0];
    const amount = h('input', { type: 'number', className: 'amount', min: '0.01', step: '0.01', required: true, value: last?.amount ?? '', 'aria-label': `Amount in ${CURRENCY} from ${s.name}` });
    const pay = button('Mark as paid', () => {
      if (amount.reportValidity())
        change(pay, () => api('POST', 'payments', { student_id: s.id, month, amount: amount.valueAsNumber }), `${s.name} paid for ${showMonth(month)}.`);
    }, { 'aria-label': `Mark ${s.name} as paid` });
    return row(s.name, belt(s.belt), h('span', { className: 'tag solid' }, 'Unpaid'), amount, alsoDue, actions(pay));
  });

  return [
    h('h1', null, 'Fees Management'),
    h('div', { className: 'toolbar' },
      field('Month', h('input', {
        type: 'month', value: month, placeholder: 'YYYY-MM',
        onchange: e => { feesMonth = /^\d{4}-(0[1-9]|1[0-2])$/.test(e.target.value) ? e.target.value : null; pageAt = {}; render(); },
      })),
      h('div', { className: 'choice', role: 'group', 'aria-label': 'Show' }, ['All', 'Unpaid', 'Paid'].map(f =>
        button(f, () => { feesFilter = f; pageAt = {}; render(); }, { 'aria-pressed': f === feesFilter }))),
      h('p', null, `${paid.size} of ${due.length} paid, ${money(total)} collected`)),
    table(['Student', 'Belt', 'Status', `Amount (${CURRENCY})`, 'Other unpaid months', ''], rows,
      due.length ? `No ${feesFilter.toLowerCase()} fees for ${showMonth(month)}.` : `No fees are due for ${showMonth(month)}.`),
  ];
}

let examDate = '';

async function promotion() {
  const day = today();
  const [students, exams] = await Promise.all([api('GET', 'students'), api('GET', 'exams')]);
  const open = exams.filter(e => !e.result);
  const waiting = new Set(open.map(e => e.student_id));
  const current = byId(students);
  const eligible = students.filter(s => s.active && !waiting.has(s.id) && rank(s.belt) < BELTS.length - 1);

  const to = h('select', { name: 'to_belt', required: true });
  const pick = h('select', { name: 'student_id', required: true, onchange: () => fillBelts() },
    h('option', { value: '' }, 'Choose'), eligible.map(s => h('option', { value: s.id }, `${s.name} (${s.belt})`)));
  const fillBelts = () => {
    const s = current.get(Number(pick.value));
    to.replaceChildren(...options(s ? BELTS.slice(rank(s.belt) + 1).map(b => b.name) : []));
  };
  const form = h('form', { className: 'fields' },
    field('Student', pick, 'wide'), field('Exam for belt', to),
    field('Exam date', h('input', { name: 'date', type: 'date', required: true, value: examDate })),
    h('button', { className: 'primary' }, 'Schedule exam'));
  form.onsubmit = e => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    examDate = body.date; // kept, because a group usually sits the exam on one day
    change(form.querySelector('.primary'), () => api('POST', 'exams', { ...body, student_id: Number(body.student_id) }),
      `Exam scheduled for ${current.get(Number(body.student_id)).name}.`);
  };

  const record = (e, result) => ev => {
    const text = result === 'pass' ? `${e.name} passed and moves to ${e.to_belt} belt?` : `${e.name} did not pass and keeps the ${current.get(e.student_id).belt} belt?`;
    if (confirm(text + ' This result is final.'))
      change(ev.target, () => api('PUT', 'exams/' + e.id, { result }), result === 'pass' ? `${e.name} is now ${e.to_belt} belt.` : `Result saved for ${e.name}.`);
  };
  const cancel = e => ev => {
    if (confirm(`Cancel ${e.name}'s exam on ${showDate(e.date)}?`))
      change(ev.target, () => api('DELETE', 'exams/' + e.id), `Exam cancelled for ${e.name}.`);
  };

  return [
    h('h1', null, 'Belt Promotion'),
    h('h2', null, 'Schedule an exam'), form,
    h('section', null, h('h2', null, 'Scheduled exams'),
      table(['Student', 'Current belt', 'Exam for', 'Date', ''], open.map(e => row(
        e.name, belt(current.get(e.student_id).belt), belt(e.to_belt), num(showDate(e.date)),
        actions(
          e.date <= day && button('Passed', record(e, 'pass'), { 'aria-label': `${e.name} passed` }),
          e.date <= day && button('Did not pass', record(e, 'fail'), { 'aria-label': `${e.name} did not pass` }),
          button('Cancel exam', cancel(e), { 'aria-label': `Cancel exam for ${e.name}` })))), 'No exams scheduled.')),
    h('section', null, h('h2', null, 'Past results'),
      table(['Student', 'From', 'Exam for', 'Date', 'Result'], exams.filter(e => e.result).reverse().map(e => row(
        e.name, belt(e.from_belt), belt(e.to_belt), num(showDate(e.date)),
        h('span', { className: e.result === 'pass' ? 'tag solid' : 'tag' }, e.result === 'pass' ? 'Passed' : 'Did not pass'))), 'No results yet.')),
  ];
}

// ---------- routing ----------

const PAGES = { dashboard, registration, attendance, fees, promotion };
const pageName = () => Object.hasOwn(PAGES, location.hash.slice(1)) ? location.hash.slice(1) : 'dashboard';
let latest = 0;

async function render() {
  const turn = ++latest;
  const name = pageName();
  let nodes;
  try { nodes = await PAGES[name](); } catch (e) {
    nodes = [h('h1', null, 'This page could not load'), h('p', null, e.message)];
  }
  if (turn !== latest) return; // a newer page was opened meanwhile
  main.replaceChildren(...nodes.filter(Boolean));
  for (const a of document.querySelectorAll('header nav a')) {
    if (a.hash === '#' + name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  document.title = `${main.querySelector('h1').textContent} | Taekwondo Academy`;
}

document.querySelector('.skip').onclick = e => { e.preventDefault(); main.focus(); };
addEventListener('hashchange', async () => { editing = null; pageAt = {}; message.textContent = ''; await render(); scrollTo(0, 0); main.focus(); });
render();
