const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let SCHEMA = [], VALUES = {}, SECRETS = {};
let toastTimer = null;

// Phiên đăng nhập hết hạn / bị đổi mật khẩu ở nơi khác -> mọi API trả 401 -> quay về trang đăng nhập
const _fetch = window.fetch.bind(window);
window.fetch = async (...args) => {
  const res = await _fetch(...args);
  if (res.status === 401 && !String(args[0]).includes('api/auth/')) location.replace('login');
  return res;
};

async function logout() {
  await fetch('api/auth/logout', { method: 'POST' });
  location.replace('login');
}

function openChangePassword() {
  const dlg = document.getElementById('pwDialog');
  document.getElementById('pwForm').reset();
  document.getElementById('pwErr').textContent = '';
  dlg.showModal();
  document.getElementById('pwCur').focus();
}

document.getElementById('pwForm').addEventListener('submit', async e => {
  e.preventDefault();
  const err = document.getElementById('pwErr');
  const cur = document.getElementById('pwCur').value, nw = document.getElementById('pwNew').value;
  if (nw !== document.getElementById('pwNew2').value) { err.textContent = 'Hai lần nhập mật khẩu mới không khớp'; return; }
  const btn = document.getElementById('pwBtn');
  btn.disabled = true; err.textContent = '';
  try {
    const res = await fetch('api/auth/change', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ current: cur, new: nw }) });
    const data = await res.json();
    if (res.ok && data.ok) { document.getElementById('pwDialog').close(); toast(data.message); }
    else err.textContent = data.message || 'Không đổi được mật khẩu';
  } catch (ex) { err.textContent = 'Lỗi kết nối server: ' + ex; }
  btn.disabled = false;
});

function toast(msg, isErr) {
  const t = document.getElementById('toast');
  t.textContent = msg;
  t.className = 'show' + (isErr ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.className = isErr ? 'err' : ''; }, isErr ? 6000 : 2500);
}

function fmt(spec, v) {
  if (spec.type !== 'range') return v;
  const n = Number(v);
  const shown = Number.isInteger(spec.step) ? n.toFixed(0) : n.toFixed(2).replace(/0$/, '');
  return shown + (spec.unit ? ' ' + spec.unit : '');
}

function field(s) {
  const v = VALUES[s.key];
  const help = s.help ? `<div class="help">${esc(s.help)}</div>` : '';
  let ctl = '';
  if (s.type === 'bool') {
    ctl = `<label class="switch"><input type="checkbox" data-key="${s.key}" ${v ? 'checked' : ''}><span></span></label>`;
  } else if (s.type === 'range') {
    ctl = `<div class="range"><input type="range" data-key="${s.key}" min="${s.min}" max="${s.max}" step="${s.step}" value="${v}"><b id="v_${s.key}">${esc(fmt(s, v))}</b></div>`;
  } else if (s.type === 'select') {
    ctl = `<select data-key="${s.key}">${s.options.map(o => `<option value="${esc(o[0])}" ${o[0] === v ? 'selected' : ''}>${esc(o[1])}</option>`).join('')}</select>`;
    if (s.reload_action) {
      ctl = `<div class="selrow">${ctl}<button type="button" class="secondary icon" title="Tải lại danh sách" onclick="reloadOptions(this, '${esc(s.reload_action)}')">↻</button></div>`;
    }
  } else if (s.type === 'secret') {
    // Khóa API: server chỉ gửi bản che + nguồn, không bao giờ gửi khóa thật
    const st = SECRETS[s.secret] || { source: 'none', masked: '' };
    const src = { dashboard: 'lưu trên Dashboard', env: 'lấy từ .env', none: 'chưa có khóa' }[st.source];
    const clear = st.source === 'dashboard'
      ? `<button type="button" class="secondary" title="Xóa khóa đã lưu, quay về .env" onclick="saveSecret('${s.secret}', true)">Xóa</button>` : '';
    const gen = s.generate
      ? `<button type="button" class="secondary" title="Tạo mã ngẫu nhiên" onclick="generateSecret('${s.secret}')">🎲</button>` : '';
    ctl = `<div class="selrow"><input type="password" autocomplete="new-password" spellcheck="false" data-secret="${esc(s.secret)}"
      placeholder="${esc(st.masked ? 'Nhập mã mới để thay' : (s.generate ? 'Nhập hoặc bấm 🎲 để tạo mã' : 'Dán khóa API'))}">${gen}<button type="button" onclick="saveSecret('${s.secret}')">Lưu</button>${clear}</div>
      <div class="keystate ${st.source}">${st.masked ? '🔑 ' + esc(st.masked) + ' · ' : ''}${esc(src)}</div>`;
  } else if (s.type === 'textarea') {
    ctl = `<textarea data-key="${s.key}" rows="4">${esc(v)}</textarea>`;
  } else {
    ctl = `<input type="text" data-key="${s.key}" value="${esc(v)}">`;
  }
  return `<div class="field${s.type === 'textarea' ? ' wide' : ''}" data-field="${s.key}"><div class="lbl">${esc(s.label)}</div>${ctl}${help}</div>`;
}

// show_if: {key: [giá trị...]} -> control chỉ hiện khi mọi key đang mang 1 trong các giá trị đó
const visible = s => !s.show_if || Object.entries(s.show_if).every(([k, vals]) => vals.includes(VALUES[k]));

// Mỗi nhóm: các control xếp theo tiêu đề phụ (section); section không còn control nào hiện thì ẩn luôn tiêu đề
function groupBody(items) {
  let html = '', sec = null;
  items.forEach(s => {
    if (s.section && s.section !== sec) {
      sec = s.section;
      html += `<div class="subhead" data-section="${esc(sec)}">${esc(sec)}</div>`;
    }
    html += field(s);
  });
  return html;
}

function applyVisibility() {
  SCHEMA.forEach(s => {
    const el = document.querySelector(`#settings [data-field="${s.key}"]`);
    if (el) el.hidden = !visible(s);
  });
  document.querySelectorAll('#settings .subhead').forEach(h => {
    const keys = SCHEMA.filter(s => s.section === h.dataset.section && s.group === h.closest('details').dataset.group);
    h.hidden = !keys.some(visible);
  });
}

function renderSettings() {
  const groups = {};
  SCHEMA.forEach(s => { (groups[s.group] = groups[s.group] || []).push(s); });
  document.getElementById('settings').innerHTML = Object.entries(groups).map(([g, items]) =>
    `<details open class="group" data-group="${esc(g)}"><summary>${esc(g)}</summary><div class="fields">${groupBody(items)}</div></details>`
  ).join('');
  document.getElementById('settings').classList.remove('muted');
  applyVisibility();
  document.querySelectorAll('#settings [data-secret]').forEach(el => {
    el.addEventListener('keydown', e => { if (e.key === 'Enter') saveSecret(el.dataset.secret); });
  });
  document.querySelectorAll('#settings [data-key]').forEach(el => {
    const key = el.dataset.key;
    const spec = SCHEMA.find(s => s.key === key);
    if (spec.type === 'range') {
      el.addEventListener('input', () => { document.getElementById('v_' + key).textContent = fmt(spec, el.value); });
      el.addEventListener('change', () => save(key, Number(el.value)));
    } else if (spec.type === 'bool') {
      el.addEventListener('change', () => save(key, el.checked));
    } else {
      el.addEventListener('change', () => save(key, el.value));
    }
  });
}

async function loadSettings() {
  const res = await fetch('api/settings');
  const data = await res.json();
  SCHEMA = data.schema; VALUES = data.values; SECRETS = data.secrets || {};
  document.getElementById('cfgfile').textContent = data.file;
  renderSettings();
}

async function save(key, value) {
  try {
    const res = await fetch('api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ [key]: value }) });
    const data = await res.json();
    VALUES = data.values;
    applyVisibility();
    const errs = Object.values(data.errors || {});
    if (errs.length) { toast('Không lưu được: ' + errs.join(', '), true); renderSettings(); }
    else {
      const spec = SCHEMA.find(s => s.key === key);
      toast('Đã lưu: ' + spec.label + (spec.type === 'textarea' ? '' : ' = ' + (spec.type === 'bool' ? (value ? 'BẬT' : 'TẮT') : fmt(spec, VALUES[key]))));
    }
  } catch (e) { toast('Lỗi kết nối server: ' + e, true); }
}

async function action(name, body) {
  try {
    const res = await fetch('api/action/' + name, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    const data = await res.json();
    toast(data.message || (data.ok ? 'Xong' : 'Lỗi'), !data.ok);
    if (data.schema) SCHEMA = data.schema;
    if (data.values) { VALUES = data.values; renderSettings(); }
    if (name === 'clear_history') document.getElementById('logs').innerHTML = '<span class="muted">Đã xóa lịch sử.</span>';
    return data;
  } catch (e) { toast('Lỗi kết nối server: ' + e, true); }
}

function generateSecret(name) {
  // Mã hex 32 ký tự (128 bit) — an toàn trong URL, dễ dán vào secrets.h
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  const input = document.querySelector(`#settings [data-secret="${name}"]`);
  input.type = 'text';
  input.value = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  input.select();
  toast('Đã tạo mã — sao chép vào thiết bị rồi bấm Lưu (sau khi lưu sẽ không xem lại được)');
}

async function saveSecret(name, clear) {
  const input = document.querySelector(`#settings [data-secret="${name}"]`);
  const value = clear ? '' : (input?.value || '').trim();
  if (!clear && !value) { toast('Chưa nhập khóa', true); return; }
  if (clear && !confirm('Xóa khóa đã lưu trên Dashboard? (sẽ dùng khóa trong .env nếu có)')) return;
  try {
    const res = await fetch('api/secrets', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ [name]: value }) });
    const data = await res.json();
    if (data.secrets) SECRETS = data.secrets;
    if (data.schema) SCHEMA = data.schema;
    toast(data.message || (data.ok ? 'Đã lưu' : 'Lỗi'), !data.ok);
    renderSettings();
    refresh();
  } catch (e) { toast('Lỗi kết nối server: ' + e, true); }
}

async function reloadOptions(btn, name) {
  btn.disabled = true; btn.textContent = '⏳';
  await action(name);  // thành công -> renderSettings() dựng lại nút
  btn.disabled = false; btn.textContent = '↻';
}

async function testTts() {
  const btn = document.getElementById('btnTest');
  btn.disabled = true; btn.textContent = '⏳ Đang tổng hợp...';
  await action('test_tts', { text: document.getElementById('testText').value });
  btn.disabled = false; btn.textContent = '🔈 Phát thử ra loa';
}

function renderDevices(devs) {
  if (!devs.length) return '<span class="muted">Chưa có thiết bị nào kết nối (ESP32 tự kết nối lại mỗi 3 giây).</span>';
  return devs.map(d => {
    const scale = Math.max(d.level, d.start_thr * 1.4, 1);
    const p = x => Math.min(100, x / scale * 100).toFixed(1);
    return `<div class="dev">
      <div class="devhead"><b>${esc(d.addr)}</b>
        <span class="badge">${esc(d.state)}</span>
        <span class="badge ${d.tts ? 'on' : 'off'}">Loa ${d.tts ? 'BẬT' : 'TẮT'}${d.tts_forced ? ' (theo URL)' : ''}</span>
        <span class="small muted">kết nối từ ${esc(d.since)}</span></div>
      <div class="meter"><div class="fill" style="width:${p(d.level)}%"></div>
        <i class="mk floor" style="left:${p(d.floor)}%"></i><i class="mk cont" style="left:${p(d.cont_thr)}%"></i><i class="mk start" style="left:${p(d.start_thr)}%"></i></div>
      <div class="small muted">Mức mic ${d.level} · Nền ồn ${d.floor} · Ngưỡng duy trì ${d.cont_thr} · Ngưỡng bắt đầu ${d.start_thr}</div>
    </div>`;
  }).join('');
}

async function refresh() {
  try {
    const res = await fetch('api/state');
    const data = await res.json();
    const mode = document.getElementById('mode');
    mode.textContent = data.ai_mode;
    mode.style.color = data.has_api_key ? 'var(--ok)' : 'var(--warn)';
    document.getElementById('logfile').textContent = data.log_file;
    document.getElementById('devices').innerHTML = renderDevices(data.devices || []);
    if (data.logs.length > 0) {
      document.getElementById('logs').innerHTML = data.logs.slice().reverse().map(l =>
        `<div class="msg">
          <div class="small muted">[${esc(l.time)}] Lượt #${esc(l.turn || '1')} (${esc(l.latency)})${l.voice ? ' · Giọng ' + esc(l.voice) : ''}</div>
          <div>🧑 <b>Bạn:</b> ${esc(l.user)}</div>
          <div style="color:var(--accent);margin-top:4px">🤖 <b>AI:</b> ${esc(l.ai)}</div>
        </div>`
      ).join('');
    }
    if (data.events.length > 0) {
      document.getElementById('events').innerHTML = data.events.slice().reverse().map(e =>
        `<div class="evt"><span class="muted">[${esc(e.time)}]</span> <span class="badge">${esc(e.stage)}</span> ${esc(e.message)}</div>`
      ).join('');
    }
  } catch (err) {}
}

loadSettings().catch(e => toast('Không tải được cài đặt: ' + e, true));
refresh();
setInterval(refresh, 700);
