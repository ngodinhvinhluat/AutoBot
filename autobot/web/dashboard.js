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
        ${d.volume != null ? `<span class="badge">Âm lượng ${d.volume}%</span>` : ''}
        ${d.face ? `<span class="badge on">${esc(d.face)}</span>` : ''}
        <span class="small muted">kết nối từ ${esc(d.since)}${d.key ? ` · mã thiết bị <code>${esc(d.key)}</code>` : ''}</span></div>
      <div class="meter"><div class="fill" style="width:${p(d.level)}%"></div>
        <i class="mk floor" style="left:${p(d.floor)}%"></i><i class="mk cont" style="left:${p(d.cont_thr)}%"></i><i class="mk start" style="left:${p(d.start_thr)}%"></i></div>
      <div class="small muted">Mức mic ${d.level} · Nền ồn ${d.floor} · Ngưỡng duy trì ${d.cont_thr} · Ngưỡng bắt đầu ${d.start_thr}</div>
    </div>`;
  }).join('');
}

// ---------- Camera & khuôn mặt ----------
let CAM_IDS = '', CAM_SEQ = {}, PEOPLE = [];
const CALL_HINTS = ['anh', 'chị', 'em', 'bạn', 'cô', 'chú', 'bác', 'ông', 'bà', 'bé'];

function camInfo(c) {
  const last = c.last
    ? (c.last.known
      ? `<span class="ok">✔ ${esc(c.last.name)}</span> · điểm ${c.last.score.toFixed(2)}`
      : `<span class="warn">? người lạ</span>${c.last.name ? ` · giống ${esc(c.last.name)} nhất (${c.last.score.toFixed(2)})` : ''}`)
      + ` · ${c.last.ms} ms · ${c.live_age}s trước`
    : '<span class="muted">Không thấy ai</span>';
  return `<div><b>${esc(c.name)}</b> <span class="small muted">${esc(c.addr)} · từ ${esc(c.since)} · ${c.frames} ảnh</span></div>
    <div class="small">${c.dev ? `Gắn với thiết bị <code>${esc(c.dev)}</code>` : 'Dùng chung cho mọi thiết bị'}</div>
    <div style="margin-top:6px">${last}</div>
    ${c.seen ? `<div class="small muted" style="margin-top:4px">Lượt nói lúc này sẽ dùng: ${esc(c.seen)}</div>` : ''}`;
}

function renderCameras(cams) {
  const box = document.getElementById('cameras');
  const ids = cams.map(c => c.id).join(',');
  if (!cams.length) {
    if (CAM_IDS !== '') { CAM_IDS = ''; CAM_SEQ = {}; }
    box.innerHTML = '<span class="muted">Chưa có camera nào kết nối. Chạy <code>python face_client.py --server ws://&lt;IP server&gt;:8000</code> trên máy cắm camera.</span>';
    return;
  }
  if (ids !== CAM_IDS) {
    CAM_IDS = ids; CAM_SEQ = {};
    box.classList.remove('muted');
    box.innerHTML = cams.map(c => `<div class="cam">
      <div class="camimg"><img id="camimg_${c.id}" alt=""/><span id="camnone_${c.id}">Không thấy mặt</span></div>
      <div class="caminfo"><div id="caminfo_${c.id}"></div>
        <button style="margin-top:8px" onclick="enrollFromCamera(${c.id})">📸 Lưu khuôn mặt này</button></div>
    </div>`).join('');
  }
  cams.forEach(c => {
    document.getElementById('caminfo_' + c.id).innerHTML = camInfo(c);
    const img = document.getElementById('camimg_' + c.id);
    img.hidden = !c.live_seq;
    document.getElementById('camnone_' + c.id).hidden = !!c.live_seq;
    if (c.live_seq && CAM_SEQ[c.id] !== c.live_seq) {
      CAM_SEQ[c.id] = c.live_seq;
      img.src = `api/faces/live/${c.id}?s=${c.live_seq}`;  // ảnh đang hiện giữ nguyên tới khi ảnh mới tải xong
    }
  });
}

function renderPeople() {
  const box = document.getElementById('people');
  if (!PEOPLE.length) { box.innerHTML = '<span class="muted small">Chưa đăng ký khuôn mặt nào.</span>'; return; }
  box.innerHTML = `<div class="small muted" style="margin-bottom:6px">Đã đăng ký ${PEOPLE.length} người</div>` + PEOPLE.map(p => `<div class="person">
    <b>${esc(p.name)}</b> <span class="small muted">AI gọi là</span> “${esc(p.call)}”
    <span class="badge">${p.samples} mẫu</span>
    <span class="grow"></span>
    <button class="secondary" title="Điền sẵn tên để thêm mẫu" onclick="prepareSample('${esc(p.id)}')">➕ Thêm mẫu</button>
    <button class="secondary" onclick="editCall('${esc(p.id)}')">✏️ Cách gọi</button>
    <button class="secondary" onclick="deletePerson('${esc(p.id)}')">🗑️</button>
  </div>`).join('');
}

async function loadPeople() {
  const res = await fetch('api/faces');
  PEOPLE = (await res.json()).people || [];
  renderPeople();
}

async function facePost(url, body) {
  try {
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    const data = await res.json();
    toast(data.message || (data.ok ? 'Xong' : 'Lỗi'), !data.ok);
    if (data.people) { PEOPLE = data.people; renderPeople(); }
    return data;
  } catch (e) { toast('Lỗi kết nối server: ' + e, true); return {}; }
}

function enrollFields() {
  const name = document.getElementById('faceName').value.trim();
  const call = document.getElementById('faceCall').value.trim() || name;
  if (!name) { toast('Nhập tên người cần đăng ký trước', true); document.getElementById('faceName').focus(); return null; }
  return { name, call };
}

async function enrollFromCamera(camId) {
  const f = enrollFields();
  if (f) await facePost('api/faces/enroll', { ...f, source: 'camera', camera: camId });
}

async function enrollFromPhoto(input) {
  const file = input.files[0];
  input.value = '';
  const f = enrollFields();
  if (!file || !f) return;
  try {
    // Thu nhỏ ở trình duyệt (cạnh dài <= 1280) cho nhẹ đường truyền
    const bmp = await createImageBitmap(file);
    const k = Math.min(1, 1280 / Math.max(bmp.width, bmp.height));
    const cv = document.createElement('canvas');
    cv.width = Math.round(bmp.width * k); cv.height = Math.round(bmp.height * k);
    cv.getContext('2d').drawImage(bmp, 0, 0, cv.width, cv.height);
    toast('Đang phân tích ảnh...');
    await facePost('api/faces/enroll', { ...f, source: 'photo', image: cv.toDataURL('image/jpeg', 0.92) });
  } catch (e) { toast('Không đọc được ảnh: ' + e, true); }
}

function prepareSample(id) {
  const p = PEOPLE.find(x => x.id === id);
  if (!p) return;
  document.getElementById('faceName').value = p.name;
  document.getElementById('faceCall').value = p.call;
  toast(`Đã điền ${p.name} — đứng trước camera (đổi góc mặt) rồi bấm 📸, hoặc chọn ảnh`);
}

async function editCall(id) {
  const p = PEOPLE.find(x => x.id === id);
  const call = p && prompt(`AI gọi ${p.name} là gì? (VD: anh ${p.name}, chị ${p.name}, bé ${p.name})`, p.call);
  if (call && call.trim()) await facePost(`api/faces/${id}/update`, { call: call.trim() });
}

async function deletePerson(id) {
  const p = PEOPLE.find(x => x.id === id);
  if (p && confirm(`Xóa toàn bộ ${p.samples} mẫu khuôn mặt của ${p.name}?`)) await facePost(`api/faces/${id}/delete`);
}

document.getElementById('facePhoto').addEventListener('change', e => enrollFromPhoto(e.target));
document.getElementById('faceName').addEventListener('input', e => {
  const n = e.target.value.trim();
  document.getElementById('callHints').innerHTML = n ? CALL_HINTS.map(h => `<option value="${esc(h + ' ' + n)}">`).join('') : '';
});

// ---------- Cài đặt giọng nói (nhận ra người quen qua giọng) ----------
let VOICE_PEOPLE = [], VOICE_TURNS = [], VOICE_SIG = { people: '', turns: '' }, VOICE_TIMER = null, VOICE_BUSY = false;
const VOICE_SEL = new Set();  // turn_id đang tick — giữ qua các lần tự tải lại

function openVoiceSettings() {
  const dlg = document.getElementById('voiceDialog');
  if (!dlg.open) dlg.showModal();
  dlg.appendChild(document.getElementById('toast'));  // modal nằm trên cùng -> đưa toast vào trong để vẫn thấy thông báo
  VOICE_SIG = { people: '', turns: '' };
  loadVoices();
  clearInterval(VOICE_TIMER);
  VOICE_TIMER = setInterval(() => loadVoices(), 3000);
}

function closeVoiceSettings() {
  document.getElementById('voiceDialog').close();
}

function renderVoiceStatus(data) {
  const parts = [data.enabled
    ? '<span class="badge on">ĐANG BẬT</span> Nhận ra người quen qua giọng nói'
    : '<span class="badge off">ĐANG TẮT</span> Nhận ra người quen qua giọng nói — bật mục <b>“Nhận ra người quen qua giọng nói”</b> trong nhóm <b>🤖 Trí tuệ nhân tạo</b> ở bảng Cài đặt để dùng'];
  parts.push(data.model_ready
    ? '<span class="ok">✅ Model nhận diện đã sẵn sàng</span>'
    : (data.enabled ? '<span class="warn">⏳ Model nhận diện đang nạp (lần đầu tải ~84MB)...</span>' : '<span class="muted">Model nhận diện chưa nạp</span>'));
  document.getElementById('voiceStatus').innerHTML = parts.map(p => `<div>${p}</div>`).join('');
}

function renderVoicePeople() {
  const box = document.getElementById('voicePeople');
  // Giữ chữ đang sửa dở ở ô "AI gọi là" khi danh sách được vẽ lại
  const dirty = {};
  box.querySelectorAll('input[data-id]').forEach(i => { if (i.value !== i.dataset.orig) dirty[i.dataset.id] = i.value; });
  const focusId = document.activeElement && box.contains(document.activeElement) ? document.activeElement.dataset.id : null;
  document.getElementById('voiceNameHints').innerHTML = VOICE_PEOPLE.map(p => `<option value="${esc(p.name)}">`).join('');
  if (!VOICE_PEOPLE.length) {
    box.className = 'muted small';
    box.innerHTML = 'Chưa đăng ký giọng ai. Hãy nói vài câu với robot, rồi chọn các lượt nói của mình ở mục <b>Lượt nói gần đây</b> bên dưới và gán tên.';
    return;
  }
  box.className = '';
  box.innerHTML = `<table class="vtable"><thead><tr><th>Tên</th><th>AI gọi là</th><th>Mẫu</th><th></th></tr></thead><tbody>` +
    VOICE_PEOPLE.map(p => `<tr>
      <td><b>${esc(p.name)}</b></td>
      <td><div class="selrow"><input type="text" maxlength="60" data-id="${esc(p.id)}" data-orig="${esc(p.call)}" value="${esc(p.id in dirty ? dirty[p.id] : p.call)}"/>
        <button type="button" class="secondary" data-act="save" data-id="${esc(p.id)}">Lưu</button></div></td>
      <td><span class="badge${p.samples < 3 ? ' off' : ''}" title="${p.samples < 3 ? 'Nên có 3-5 mẫu' : ''}">${esc(p.samples)} mẫu</span></td>
      <td><button type="button" class="secondary" data-act="del" data-id="${esc(p.id)}" title="Xóa giọng của người này">🗑️ Xóa</button></td>
    </tr>`).join('') + '</tbody></table>';
  if (focusId) { const el = box.querySelector(`input[data-id="${CSS.escape(focusId)}"]`); if (el) el.focus(); }
}

function voiceTurnLabel(t) {
  const sc = Number(t.score || 0).toFixed(2);
  if (t.match) return `<span class="ok">✅ nhận ra: ${esc(t.match)} (${sc})</span>`;
  if (t.best) return `<span class="warn">❓ người lạ — giống ${esc(t.best)} nhất ${sc}</span>`;
  return '<span class="warn">❓ người lạ</span>';
}

function renderVoiceTurns() {
  const box = document.getElementById('voiceTurns');
  const ids = new Set(VOICE_TURNS.map(t => t.turn_id));
  [...VOICE_SEL].forEach(id => { if (!ids.has(id)) VOICE_SEL.delete(id); });  // lượt đã rơi khỏi danh sách
  if (!VOICE_TURNS.length) {
    box.className = 'vturns muted small';
    box.innerHTML = 'Chưa có lượt nói nào (từ lúc server khởi động). Hãy nói vài câu với robot — danh sách tự cập nhật.';
  } else {
    box.className = 'vturns';
    box.innerHTML = VOICE_TURNS.map(t => `<label class="vturn">
      <input type="checkbox" data-turn="${esc(t.turn_id)}"${VOICE_SEL.has(t.turn_id) ? ' checked' : ''}/>
      <span class="vmeta small muted">${esc(t.time)} · ${esc(t.device || '?')} · ${esc(Number(t.seconds || 0).toFixed(1))}s</span>
      <span class="vtext">${t.text ? '“' + esc(t.text) + '”' : '<i class="muted">(không có chữ)</i>'}</span>
      <span class="vlabel small">${voiceTurnLabel(t)}</span>
    </label>`).join('');
  }
  updateVoiceAssignBtn();
}

function updateVoiceAssignBtn() {
  const n = VOICE_SEL.size;
  const btn = document.getElementById('voiceAssign');
  btn.textContent = n ? `Gán ${n} lượt đã chọn` : 'Gán các lượt đã chọn';
}

function applyVoiceData(data) {
  if (data.people) {
    const sig = JSON.stringify(data.people);
    VOICE_PEOPLE = data.people;
    if (sig !== VOICE_SIG.people) { VOICE_SIG.people = sig; renderVoicePeople(); }
  }
  if (data.turns) {
    const sig = JSON.stringify(data.turns);
    VOICE_TURNS = data.turns;
    if (sig !== VOICE_SIG.turns) { VOICE_SIG.turns = sig; renderVoiceTurns(); }
  }
}

async function loadVoices(manual) {
  if (VOICE_BUSY || !document.getElementById('voiceDialog').open) return;
  VOICE_BUSY = true;
  try {
    const res = await fetch('api/voices');
    const data = await res.json();
    if (!res.ok) throw new Error(data.message || res.status);
    renderVoiceStatus(data);
    applyVoiceData(data);
    if (manual) toast('Đã tải lại');
  } catch (e) { if (manual) toast('Không tải được dữ liệu giọng nói: ' + e, true); }
  VOICE_BUSY = false;
}

async function voicePost(url, body) {
  try {
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    const data = await res.json();
    toast(data.message || (data.ok ? 'Xong' : 'Lỗi'), !data.ok);
    if (data.people) applyVoiceData({ people: data.people });
    return data;
  } catch (e) { toast('Lỗi kết nối server: ' + e, true); return {}; }
}

async function assignVoiceTurns() {
  const nameEl = document.getElementById('voiceName');
  const name = nameEl.value.trim();
  const call = document.getElementById('voiceCall').value.trim();  // để trống = giữ cách gọi cũ / mặc định = tên
  const turn_ids = VOICE_TURNS.map(t => t.turn_id).filter(id => VOICE_SEL.has(id));
  if (!turn_ids.length) { toast('Tick chọn ít nhất một lượt nói ở danh sách trên', true); return; }
  if (!name) { toast('Nhập tên người nói trước', true); nameEl.focus(); return; }
  const btn = document.getElementById('voiceAssign');
  btn.disabled = true;
  const data = await voicePost('api/voices/enroll', { name, call, turn_ids });
  btn.disabled = false;
  if (data.ok) { VOICE_SEL.clear(); VOICE_SIG.turns = ''; }
  loadVoices();
}

function voiceNameChanged() {
  const n = document.getElementById('voiceName').value.trim();
  const p = VOICE_PEOPLE.find(x => x.name.toLowerCase() === n.toLowerCase());
  document.getElementById('voiceCall').placeholder = p ? `AI gọi là (để trống = giữ “${p.call}”)` : 'AI gọi là (VD: anh Luật)';
  document.getElementById('callHints').innerHTML = n ? CALL_HINTS.map(h => `<option value="${esc(h + ' ' + n)}">`).join('') : '';
}

(() => {
  const dlg = document.getElementById('voiceDialog');
  dlg.addEventListener('close', () => {
    clearInterval(VOICE_TIMER); VOICE_TIMER = null;
    document.body.appendChild(document.getElementById('toast'));
  });
  dlg.addEventListener('click', e => { if (e.target === dlg) closeVoiceSettings(); });  // bấm ra nền tối
  document.getElementById('voiceName').addEventListener('input', voiceNameChanged);
  document.getElementById('voiceName').addEventListener('keydown', e => { if (e.key === 'Enter') assignVoiceTurns(); });
  document.getElementById('voiceCall').addEventListener('keydown', e => { if (e.key === 'Enter') assignVoiceTurns(); });
  document.getElementById('voiceTurns').addEventListener('change', e => {
    const id = e.target.dataset && e.target.dataset.turn;
    if (!id) return;
    if (e.target.checked) VOICE_SEL.add(id); else VOICE_SEL.delete(id);
    updateVoiceAssignBtn();
  });
  const people = document.getElementById('voicePeople');
  const saveCall = async id => {
    const input = people.querySelector(`input[data-id="${CSS.escape(id)}"]`);
    const call = input ? input.value.trim() : '';
    if (!call) { toast('Nhập cách AI gọi người này', true); if (input) input.focus(); return; }
    const data = await voicePost(`api/voices/${encodeURIComponent(id)}/update`, { call });
    if (data.ok && input) input.dataset.orig = call;
  };
  people.addEventListener('click', async e => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const id = btn.dataset.id, p = VOICE_PEOPLE.find(x => x.id === id);
    if (btn.dataset.act === 'save') await saveCall(id);
    else if (btn.dataset.act === 'del' && p && confirm(`Xóa toàn bộ ${p.samples} mẫu giọng của ${p.name}? AI sẽ không nhận ra giọng người này nữa.`))
      await voicePost(`api/voices/${encodeURIComponent(id)}/delete`);
  });
  people.addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.matches('input[data-id]')) { e.preventDefault(); saveCall(e.target.dataset.id); }
  });
})();

async function refresh() {
  try {
    const res = await fetch('api/state');
    const data = await res.json();
    const mode = document.getElementById('mode');
    mode.textContent = data.ai_mode;
    mode.style.color = data.has_api_key ? 'var(--ok)' : 'var(--warn)';
    document.getElementById('logfile').textContent = data.log_file;
    document.getElementById('devices').innerHTML = renderDevices(data.devices || []);
    renderCameras(data.cameras || []);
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

// ---------- Thư viện nhạc ----------
let TRACKS = [];
const SOURCE_LABEL = { upload: 'Tải lên', commons: 'Wikimedia Commons' };

function fmtSec(s) { s = Math.round(s || 0); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`; }

function renderTracks() {
  const box = document.getElementById('tracks');
  if (!TRACKS.length) { box.innerHTML = '<span class="muted small">Chưa có bài nào. Tải file lên, bấm 🔎 Tự tìm & tải, hoặc hỏi bot mở một bài.</span>'; return; }
  box.innerHTML = `<div class="small muted" style="margin-bottom:6px">${TRACKS.length} bài</div>` + TRACKS.map(t => {
    const src = SOURCE_LABEL[t.source] || t.source;
    const srcHtml = t.page ? `<a href="${esc(t.page)}" target="_blank" rel="noopener">${esc(src)}</a>` : esc(src);
    const alias = (t.aliases || []).length ? ` · gọi là: ${t.aliases.map(esc).join(', ')}` : '';
    return `<div class="person">
      <b>${esc(t.title)}</b> <span class="badge">${fmtSec(t.seconds)}</span>
      <span class="small muted">${srcHtml}${t.credit ? ' · ' + esc(t.credit) : ''}${alias}</span>
      <span class="grow"></span>
      <button class="secondary" title="Phát ra loa thiết bị đang rảnh" onclick="musicPost('api/music/${esc(t.id)}/play')">🔈 Phát ra loa</button>
      <button class="secondary" title="Xóa khỏi thư viện" onclick="if (confirm('Xóa bài này khỏi thư viện?')) musicPost('api/music/${esc(t.id)}/delete')">🗑️</button>
    </div>`;
  }).join('');
}

async function loadTracks() {
  const res = await fetch('api/music');
  TRACKS = (await res.json()).tracks || [];
  renderTracks();
}

async function musicPost(url, body, raw) {
  try {
    const opts = raw ? { method: 'POST', body: raw } : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) };
    const res = await fetch(url, opts);
    const data = await res.json();
    toast(data.message || (data.ok ? 'Xong' : 'Lỗi'), !data.ok);
    if (data.tracks) { TRACKS = data.tracks; renderTracks(); }
    return data;
  } catch (e) { toast('Lỗi kết nối server: ' + e, true); return {}; }
}

async function fetchMusic() {
  const q = document.getElementById('musicTitle').value.trim();
  if (!q) { toast('Nhập tên bài cần tìm trước', true); document.getElementById('musicTitle').focus(); return; }
  const btn = document.getElementById('musicFetch');
  btn.disabled = true; btn.textContent = '⏳ Đang tìm...';
  await musicPost('api/music/fetch', { query: q });
  btn.disabled = false; btn.textContent = '🔎 Tự tìm & tải';
}

document.getElementById('musicFile').addEventListener('change', async e => {
  const f = e.target.files[0];
  e.target.value = '';
  if (!f) return;
  const titleEl = document.getElementById('musicTitle');
  const title = titleEl.value.trim() || f.name.replace(/\.[^.]+$/, '');
  const artist = document.getElementById('musicArtist').value.trim();
  toast(`Đang tải lên "${title}"...`);
  const data = await musicPost(`api/music/upload?title=${encodeURIComponent(title)}&artist=${encodeURIComponent(artist)}`, null, f);
  if (data.ok) { titleEl.value = ''; document.getElementById('musicArtist').value = ''; }
});

loadSettings().catch(e => toast('Không tải được cài đặt: ' + e, true));
loadPeople().catch(e => toast('Không tải được danh sách khuôn mặt: ' + e, true));
loadTracks().catch(e => toast('Không tải được thư viện nhạc: ' + e, true));
setInterval(() => loadTracks().catch(() => {}), 15000);  // bài bot tự tải trong lúc trò chuyện
refresh();
setInterval(refresh, 700);
