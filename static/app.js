const CURRENCY = '₹';
const main = document.getElementById('main');
const BELTS = await (await fetch('static/belts.json')).json(); // lowest to highest
const PAGE_SIZE = 25;
const message = document.getElementById('message');
const phone = matchMedia('(max-width: 700px)'); // same width as in style.css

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

// On a phone the form itself takes the focus, so the keyboard does not cover it at once.
function openForm(form) {
  (phone.matches ? form : form.querySelector('input:not([readonly])')).focus({ preventScroll: phone.matches });
  if (phone.matches) form.parentElement.scrollIntoView();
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
const code = (prefix, n) => `${prefix}-${String(n).padStart(4, '0')}`;
const studentId = s => code('TKD', s.student_no);
const nameOf = s => h('span', null, s.name, h('small', null, studentId(s)));
const matches = (s, q) => `${s.name} ${studentId(s)}`.toLowerCase().includes(q.trim().toLowerCase());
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
  for (const r of rows) [...r.cells].forEach((c, i) => { 
    if (i && heads[i]) c.dataset.label = heads[i];
    c.classList.toggle('blank', c.textContent === '–');
  });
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
      tile(unpaid.length, 'With pending fees', '#fees'),
      tile(upcoming.length, 'Upcoming exams', '#promotion')),
    h('div', { className: 'columns' },
      h('section', null, h('h2', null, 'Fees pending'),
        table(['Student', 'Belt', 'Pending months'],
          unpaid.map(s => row(nameOf(s), belt(s.belt), monthList(s.unpaid))),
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

// Shrinks a picture to a small JPEG, which also drops the place and time phones store in it.
async function shrink(file) {
  let picture;
  try { picture = await createImageBitmap(file); } catch { throw new Error('That photo could not be read. Choose a JPG or PNG picture.'); }
  const scale = Math.min(1, 480 / Math.max(picture.width, picture.height));
  const canvas = h('canvas', { width: Math.max(1, Math.round(picture.width * scale)), height: Math.max(1, Math.round(picture.height * scale)) });
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#fff'; // behind transparent pictures
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(picture, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL('image/jpeg', 0.85);
}

async function registration() {
  const [students, lists, current] = await Promise.all([
    api('GET', 'students'), api('GET', 'lists'), editing && api('GET', 'students/' + editing),
  ]);
  const value = name => current?.[name] ?? '';
  const text = (label, name, { wide, ...props } = {}) => field(label, h('input', { name, maxLength: 100, value: value(name), ...props }), wide ? 'full' : '');
  const choose = (label, name, values, props) => field(label, h('select', { name, ...props }, h('option', { value: '' }, 'Choose'), options(values, value(name))));
  const mobile = { type: 'tel', maxLength: 16, inputMode: 'tel' };
  const readOnly = (label, v) => field(label, h('input', { readOnly: true, tabIndex: -1, value: v }));
  const group = (title, ...fields) => h('fieldset', null, h('legend', null, title), h('div', { className: 'grid' }, fields));

  const ageOut = h('input', { readOnly: true, tabIndex: -1, value: value('age') });
  const preview = h('img', { alt: 'Student photo', hidden: !current?.has_photo });
  if (current?.has_photo) preview.src = `api/students/${current.id}/photo`;
  let photo = null;
  const photoInput = h('input', {
    type: 'file', accept: 'image/*',
    onchange: async () => {
      const file = photoInput.files[0];
      photo = file ? shrink(file) : null;
      try {
        const url = await photo;
        if (url && file === photoInput.files[0]) { preview.src = url; preview.hidden = false; }
      } catch (e) { photo = null; photoInput.value = ''; say(e.message); }
    },
  });

  const picks = { branch: h('select', { name: 'branch' }), coach: h('select', { name: 'coach' }) };
  const fillPick = (kind, chosen) => picks[kind].replaceChildren(h('option', { value: '' }, 'Choose'),
    ...options([...new Set([...lists[kind].map(x => x.name), value(kind)])].filter(Boolean), chosen));
  for (const kind in picks) fillPick(kind, value(kind));

  const form = h('form', { className: 'student', autocomplete: 'off', tabIndex: -1 },
    group('Personal details',
      readOnly('Student ID', current ? studentId(current) : 'Given when saved'),
      text('Full name *', 'name', { wide: true, required: true }),
      field('Date of birth *', h('input', {
        name: 'dob', type: 'date', required: true, max: today(), value: value('dob'),
        oninput: e => {
          const dob = e.target.value, now = today();
          const age = now.slice(0, 4) - dob.slice(0, 4) - (now.slice(5) < dob.slice(5) ? 1 : 0);
          ageOut.value = dob && age >= 0 && age <= 100 ? age : '';
        },
      })),
      field('Age', ageOut),
      choose('Gender *', 'gender', ['Male', 'Female', 'Other'], { required: true }),
      choose('Blood group', 'blood_group', ['A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-']),
      text('School name', 'school', { wide: true, maxLength: 120 }),
      text('Class / standard', 'class_name', { wide: true, maxLength: 30 }),
      text('Address', 'address', { wide: true, maxLength: 250 }),
      text('City', 'city', { maxLength: 60 }),
      text('Pin code', 'pin_code', { maxLength: 6, inputMode: 'numeric', pattern: '[1-9][0-9]{5}', title: '6 digits' }),
      h('div', { className: 'photo' }, field('Student photo', photoInput), preview)),
    group('Parent / guardian details',
      text('Father name', 'father_name', { wide: true }), text('Mother name', 'mother_name', { wide: true }), text('Guardian name', 'guardian_name', { wide: true }),
      text('Mobile number', 'mobile', mobile), text('Alternate mobile', 'alt_mobile', mobile),
      text('Email ID', 'email', { wide: true, type: 'email', maxLength: 120 }), text('Emergency contact name', 'emergency_name', { wide: true }),
      text('Emergency contact number', 'emergency_mobile', { ...mobile, wide: true })),
    group('Taekwondo training details',
      readOnly('Registration date', !current ? showDate(today()) : current.registered_on ? showDate(current.registered_on) : 'Not recorded'),
      text('Academy name', 'academy_name', { wide: true, maxLength: 120, value: current ? value('academy_name') : lists.academy_name }),
      field('Training branch', picks.branch),
      text('Joining date', 'joined_on', { type: 'date', value: current ? value('joined_on') : today() }),
      choose('Batch timing', 'batch', ['Morning', 'Evening']),
      choose('Training level', 'level', ['Beginner', 'Intermediate', 'Advanced']),
      field('Belt rank *', h('select', { name: 'belt', required: true }, options(BELTS.map(b => b.name), current?.belt ?? BELTS[0].name))),
      choose('Previous experience', 'previous_experience', ['Yes', 'No']),
      text('Previous academy', 'previous_academy', { wide: true, maxLength: 120 }),
      field('Coach name', picks.coach),
      text('Fees start from *', 'fees_from', { wide: true, type: 'month', required: true, pattern: '\\d{4}-\\d{2}', placeholder: 'YYYY-MM', value: current?.fees_from ?? today().slice(0, 7) })),
    h('p', { className: 'hint' }, 'Fields marked * are required. Months before “Fees start from” are never counted as pending.'),
    h('div', null,
      h('button', { className: 'primary' }, current ? 'Save changes' : 'Add student'),
      current && button('Cancel', () => { editing = null; render(); })));
  form.onsubmit = e => {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    change(form.querySelector('.primary'), async () => {
      const sent = current ? Object.fromEntries(Object.entries(body).filter(([k, v]) => v !== current[k])) : body;
      const picture = await photo;
      if (picture) sent.photo = picture.split(',')[1];
      if (current) await api('PUT', 'students/' + current.id, sent); else await api('POST', 'students', sent);
      editing = null;
    }, current ? `Saved ${body.name}.` : `Added ${body.name}.`);
  };

  // Updates only the two dropdowns, so a half-filled student form is not lost.
  const listEditor = (kind, title, one) => {
    const items = h('ul', { className: 'items' });
    const input = h('input', { name: 'name', required: true, maxLength: 80 });
    const refresh = async () => {
      lists[kind] = (await api('GET', 'lists'))[kind];
      fillPick(kind, picks[kind].value);
      draw();
    };
    const draw = () => items.replaceChildren(...lists[kind].map(x => h('li', null, x.name, button('Remove', e => {
      if (confirm(`Remove ${x.name} from the list? Students who already have it keep it.`))
        change(e.target, async () => { await api('DELETE', 'lists/' + x.id); await refresh(); });
    }, { 'aria-label': `Remove ${x.name}` }))));
    draw();
    const add = h('form', { className: 'toolbar' }, field(`New ${one}`, input), h('button', null, 'Add'));
    add.onsubmit = e => {
      e.preventDefault();
      change(add.querySelector('button'), async () => {
        await api('POST', 'lists', { kind, name: input.value });
        input.value = '';
        await refresh();
      });
    };
    return h('section', null, h('h2', null, title), items, add);
  };

  const edit = async s => { editing = s.id; await render(); openForm(main.querySelector('form.student')); };
  const setActive = async (s, active, btn) => {
    await change(btn, async () => {
      await api('PUT', 'students/' + s.id, { active });
      if (active) editing = s.id;
    }, active
      ? `${s.name} is back. If months away should not count as pending, change “Fees start from”.`
      : `${s.name} is marked as left. Their records are kept.`);
    if (active && editing === s.id) openForm(main.querySelector('form.student'));
  };

  const list = h('div');
  const draw = () => {
    const found = students.filter(s => matches(s, search))
      .sort((a, b) => b.active - a.active);
    list.replaceChildren(table(['Name', 'Age', 'Gender', 'Belt', 'Branch', 'Batch', 'Coach', 'Mobile', 'Fees', ''],
      found.map(s => row(nameOf(s), num(String(s.age)), s.gender, belt(s.belt), s.branch || '–', s.batch || '–', s.coach || '–', s.mobile ? h('a', { className: 'num', href: 'tel:' + s.mobile }, s.mobile) : '–',
        !s.active ? h('span', { className: 'muted' }, 'Left')
          : s.unpaid.length ? h('span', { className: 'tag solid' }, 'Pending') : h('span', { className: 'tag' }, 'Paid'),
        actions(
          button('Edit', () => edit(s), { 'aria-label': `Edit ${s.name}` }),
          s.active
            ? button('Mark as left', e => {
              if (!s.unpaid.length || confirm(`${s.name} has pending fees: ${monthList(s.unpaid)}. Once marked as left, these stop showing as pending. Continue?`))
                setActive(s, 0, e.target);
            }, { 'aria-label': `Mark ${s.name} as left` })
            : button('Rejoin', e => setActive(s, 1, e.target), { 'aria-label': `Rejoin ${s.name}` })))),
      students.length ? 'No student matches that name or ID.' : 'No students yet. Fill in the form above to add the first one.'));
  };
  draw();

  return [
    h('h1', null, 'Student Registration'),
    // Phones start with the student list; the long form opens on a tap.
    h('details', { open: !phone.matches || !!current || !students.length },
      h('summary', null, h('h2', null, current ? `Edit ${current.name}` : 'New student')), form),
    h('h2', null, 'Students'),
    h('div', { className: 'toolbar' }, field('Search by name or student ID', h('input', { type: 'search', value: search, oninput: e => { search = e.target.value; pageAt = {}; draw(); } }))),
    list,
    h('div', { className: 'columns lists' }, listEditor('branch', 'Training branches', 'branch'), listEditor('coach', 'Coaches', 'coach')),
  ];
}

let attendanceDate = null;
const attendanceFilter = { branch: '', batch: '', coach: '' };

async function attendance() {
  const date = attendanceDate ?? today();
  const [students, data] = await Promise.all([api('GET', 'students'), api('GET', 'attendance?date=' + date)]);
  const marks = new Map(data.marks.map(m => [m.student_id, m]));
  const month = new Map(data.month.map(m => [m.student_id, m]));
  // The branch, batch and coach saved with the mark win over the student's present ones.
  const detail = (s, key) => (marks.get(s.id)?.[key] || s[key]);
  const everyone = students.filter(s => s.active || marks.has(s.id));
  const listed = everyone.filter(s => Object.entries(attendanceFilter).every(([k, v]) => !v || detail(s, k) === v));
  const summary = h('p', { role: 'status' });
  const summarise = () => {
    const values = listed.map(s => marks.get(s.id)?.status);
    const count = v => values.filter(x => x === v).length;
    summary.textContent = `${count('present')} present, ${count('absent')} absent, ${count('leave')} on leave, ${count(undefined)} not marked`;
  };
  summarise();

  const rows = listed.map(s => {
    const tally = month.get(s.id) ?? { present: 0, total: 0 };
    const tallyOut = num(''), idOut = num(''), timeOut = num('');
    const save = async changes => {
      const saved = await api('POST', 'attendance', { student_id: s.id, date, ...changes });
      const before = marks.get(s.id);
      const status = saved.status ?? null;
      tally.present += (status === 'present') - (before?.status === 'present');
      tally.total += (status !== null) - (before !== undefined);
      if (status) marks.set(s.id, saved); else marks.delete(s.id);
      update();
    };
    const remarks = h('input', {
      maxLength: 200, className: 'remarks', placeholder: 'Remarks', 'aria-label': `Remarks for ${s.name}`,
      onchange: () => change(remarks, () => save({ remarks: remarks.value })),
    });
    const buttons = ['present', 'absent', 'leave'].map(status => button(status[0].toUpperCase() + status.slice(1), e => {
      const before = marks.get(s.id);
      const clear = before?.status === status; // clicking the chosen one again clears it
      if (clear && before.remarks && !confirm(`Clear the attendance and remarks for ${s.name}?`)) return;
      change(e.target, () => save({ status: clear ? null : status }));
    }, { 'aria-label': `${s.name}: ${status}` }));
    const update = () => {
      const mark = marks.get(s.id);
      ['present', 'absent', 'leave'].forEach((status, i) => buttons[i].setAttribute('aria-pressed', mark?.status === status));
      idOut.textContent = mark ? `ATT-${date.replaceAll('-', '')}-${String(s.student_no).padStart(4, '0')}` : '–';
      timeOut.textContent = mark?.check_in || '–';
      remarks.value = mark?.remarks ?? '';
      remarks.disabled = !mark;
      tallyOut.textContent = tally.total ? `${tally.present} of ${tally.total}` : '–';
      summarise();
    };
    update();
    return row(nameOf(s), detail(s, 'branch') || '–', detail(s, 'batch') || '–', detail(s, 'coach') || '–',
      h('div', { className: 'choice' }, buttons), timeOut, remarks, idOut, tallyOut);
  });

  const filter = (label, key) => field(label, h('select', { onchange: e => { attendanceFilter[key] = e.target.value; pageAt = {}; render(); } },
    h('option', { value: '' }, 'All'),
    options([...new Set([...everyone.map(s => detail(s, key)), attendanceFilter[key]])].filter(Boolean).sort(), attendanceFilter[key])));
  return [
    h('h1', null, 'Attendance'),
    h('div', { className: 'toolbar' },
      field('Date', h('input', { type: 'date', value: date, max: today(), onchange: e => { attendanceDate = e.target.value || null; pageAt = {}; render(); } })),
      filter('Branch', 'branch'), filter('Batch', 'batch'), filter('Coach', 'coach'), summary),
    table(['Student', 'Branch', 'Batch', 'Coach', 'Status', 'Check-in', 'Remarks', 'Attendance ID', `Present in ${showMonth(date.slice(0, 7))}`], rows,
      everyone.length ? 'No students match these choices.' : 'No students yet. Add them under Student Registration.'),
  ];
}

let feesMonth = null;
let feesFilter = 'All';
let paying = null; // id of the student in the payment form

function paymentForm(s, month, payments) {
  // Suggest this student's last fee, or else the latest monthly fee anyone paid.
  const own = payments.last.find(x => x.student_id === s.id);
  const fee = (label, name, value, min = '0') => field(`${label} (${CURRENCY})`, h('input', { type: 'number', name, min, step: '0.01', required: true, value }));
  const total = h('input', { readOnly: true, tabIndex: -1 });
  const form = h('form', { className: 'fields', tabIndex: -1 },
    fee('Admission fee', 'admission_fee', 0),
    fee('Monthly training fee', 'monthly_fee', (own ?? payments.last[0])?.monthly_fee ?? '', '0.01'),
    fee('Discount', 'discount', own?.discount ?? 0),
    field('Total fee', total),
    field('Payment mode', h('select', { name: 'mode', required: true }, h('option', { value: '' }, 'Choose'), options(['Cash', 'UPI', 'Bank']))),
    field('Payment date', h('input', { name: 'paid_on', type: 'date', required: true, max: today(), value: today() })),
    h('button', { className: 'primary' }, 'Save payment'),
    button('Cancel', () => { paying = null; render(); }));
  const amounts = () => Object.fromEntries(['admission_fee', 'monthly_fee', 'discount'].map(k => [k, form.elements[k].valueAsNumber || 0]));
  const add = () => {
    const a = amounts();
    total.value = money(Math.round((a.admission_fee + a.monthly_fee - a.discount) * 100) / 100);
  };
  form.oninput = add;
  add();
  form.onsubmit = e => {
    e.preventDefault();
    change(form.querySelector('.primary'), async () => {
      await api('POST', 'payments', { student_id: s.id, month, ...amounts(), mode: form.elements.mode.value, paid_on: form.elements.paid_on.value });
      paying = null;
    }, `${s.name} paid for ${showMonth(month)}.`);
  };
  return form;
}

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
    if (!p) {
      return row(nameOf(s), h('span', { className: 'tag solid' }, 'Pending'), '–', '–', '–', '–', '–', '–', alsoDue,
        actions(button('Record payment', async () => {
          paying = s.id;
          await render();
          const form = main.querySelector('form.fields');
          if (form) openForm(form);
        }, { 'aria-label': `Record payment for ${s.name}` })));
    }
    return row(nameOf(s), h('span', { className: 'tag' }, 'Paid'), num(code('R', p.receipt_no)), num(money(p.admission_fee)), num(money(p.monthly_fee)),
      num(money(p.discount)), num(money(p.amount)), num([p.mode, showDate(p.paid_on)].filter(Boolean).join(', ')), alsoDue,
      actions(button('Undo', e => {
        if (confirm(`Remove ${s.name}'s ${money(p.amount)} payment for ${showMonth(month)}? Receipt ${code('R', p.receipt_no)} will no longer exist.`))
          change(e.target, () => api('DELETE', 'payments/' + p.id), `Payment removed for ${s.name}.`);
      }, { 'aria-label': `Undo payment for ${s.name}` })));
  });
  const payer = due.find(s => s.id === paying && !paid.has(s.id));

  return [
    h('h1', null, 'Fees Management'),
    h('div', { className: 'toolbar' },
      field('Month', h('input', {
        type: 'month', value: month, placeholder: 'YYYY-MM',
        onchange: e => { feesMonth = /^\d{4}-(0[1-9]|1[0-2])$/.test(e.target.value) ? e.target.value : null; paying = null; pageAt = {}; render(); },
      })),
      h('div', { className: 'choice', role: 'group', 'aria-label': 'Show' }, ['All', 'Pending', 'Paid'].map(f =>
        button(f, () => { feesFilter = f; pageAt = {}; render(); }, { 'aria-pressed': f === feesFilter }))),
      h('p', null, `${paid.size} of ${due.length} paid, ${money(total)} collected`)),
    payer && h('section', null, h('h2', null, `Record payment: ${payer.name}, ${studentId(payer)}, ${showMonth(month)}`),
      paymentForm(payer, month, payments)),
    table(['Student', 'Status', 'Receipt no.', 'Admission', 'Monthly', 'Discount', 'Total', 'Payment', 'Other pending months', ''], rows,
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
    h('option', { value: '' }, 'Choose'), eligible.map(s => h('option', { value: s.id }, `${s.name}, ${studentId(s)} (${s.belt})`)));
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
  main.dataset.page = name;
  main.replaceChildren(...nodes.filter(Boolean));
  for (const a of document.querySelectorAll('header nav a')) {
    if (a.hash === '#' + name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  }
  document.title = `${main.querySelector('h1').textContent} | Taekwondo Academy`;
}

document.querySelector('.skip').onclick = e => { e.preventDefault(); main.focus(); };
addEventListener('hashchange', async () => { editing = paying = null; pageAt = {}; message.textContent = ''; await render(); scrollTo(0, 0); main.focus(); });
render();
