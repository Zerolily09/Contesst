/* ContestHub — logic giao diện */
'use strict';
const S = {
  cfg: {},                // {} chứ không phải null: boot lỗi rồi vào Cài đặt vẫn không ném
  contests: [], accounts: [], status: {},
  checkedAt: 0,           // epoch (giây) lúc server trả hạn
  view: 'contests', acc: null, attempt: null, answers: {}, essay: '',
  editing: null, busy: false, timer: null,
  proxies: [], pxStats: {}, _forms: {}, _accData: {},
  _pickDone: null,        // hàm kết thúc modal chọn tài khoản đang chờ
};

/* đếm ngược: còn 2 ngày 3 giờ · 05:12:33 · đã hết hạn */
function countdownText(deadline) {
  if (!deadline) return '';
  const ms = Date.parse(deadline) - Date.now();
  if (!isFinite(ms)) return '';
  if (ms <= 0) return 'đã hết hạn';
  const s = Math.floor(ms / 1000);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  if (d >= 1) return h ? `còn ${d} ngày ${h} giờ` : `còn ${d} ngày`;
  if (h >= 1) return `còn ${h} giờ ${String(m).padStart(2, '0')} phút`;
  return `còn ${m}:${String(sec).padStart(2, '0')}`;
}

function startTicker() {
  if (S.timer) clearInterval(S.timer);
  S.timer = setInterval(() => {
    $$('[data-cd]').forEach(el => {
      const txt = countdownText(el.dataset.cd);
      if (txt) el.textContent = txt;
    });
  }, 1000);
}
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
/* Gắn handler ở cấp module. index.html đổi tên/bỏ một phần tử ⇒ trước đây
   `$('#x').onclick = ...` ném TypeError NGAY khi parse: cả app.js chết, boot
   không chạy, mọi nút câm. Giờ thiếu phần tử thì chỉ mất chính nút đó. */
const on = (sel, fn) => { const el = $(sel); if (el) el.onclick = fn; return el; };
const onEv = (sel, evt, fn) => { const el = $(sel); if (el) el.addEventListener(evt, fn); return el; };
const setText = (sel, txt) => { const el = $(sel); if (el) el.textContent = txt; return el; };
const esc = t => String(t == null ? '' : t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/* Dịch lỗi kỹ thuật của AI sang câu người dùng hiểu được.
   Backend trả 'ERR 401 ...', 'ERR connection refused' — hiện nguyên văn thì
   user không biết phải sửa ở đâu. */
const aiErr = (msg) => {
  const s = String(msg || '');
  if (/401|403|unauthor|invalid.*key|api.?key/i.test(s))
    return 'Khoá truy cập AI không đúng — kiểm tra lại ở tab Cài đặt.';
  if (/refused|timeout|timed out|unreachable|getaddrinfo|name resolution/i.test(s))
    return 'Không kết nối được máy chủ AI — kiểm tra địa chỉ máy chủ và mạng.';
  if (/404|model.*not.*found|no such model/i.test(s))
    return 'Máy chủ không có mô hình này — chọn mô hình khác ở Cài đặt.';
  if (/429|rate.?limit|quota/i.test(s))
    return 'Máy chủ AI đang giới hạn truy cập — chờ vài phút rồi thử lại.';
  if (/^ERR/i.test(s)) return 'Máy chủ AI báo lỗi: ' + s.replace(/^ERR\s*/, '').slice(0, 90);
  return s;
};

function toast(msg, kind = '') {
  const d = document.createElement('div');
  d.className = 'toast ' + kind;
  d.textContent = msg;   // textContent: chuỗi từ server không bao giờ thành HTML
  const wrap = $('#toast-wrap');
  if (!wrap) { console.warn(msg); return; }   // thiếu #toast-wrap không được ném
  wrap.appendChild(d);
  setTimeout(() => { d.style.opacity = '0'; d.style.transition = 'opacity .3s'; setTimeout(() => d.remove(), 320); }, 4200);
}
function setStatus(txt, ok) {
  const t = $('#status-text'), dot = $('#status-dot');
  if (t) t.textContent = txt;
  if (dot) dot.className = 'dot' + (ok ? ' ok' : '');
}
function contestByKey(k) {
  return (Array.isArray(S.contests) ? S.contests : []).find(c => c && c.key === k) || {};
}
function accById(id) {
  return (Array.isArray(S.accounts) ? S.accounts : []).find(a => a && a.id === id) || null;
}

/* ---------------- theme ---------------- */
function applyTheme() {
  const c = S.cfg || {};
  document.documentElement.setAttribute('data-theme', c.theme || 'dark');
  document.documentElement.style.setProperty('--accent', c.accent || '#4C8DFF');
  document.documentElement.style.setProperty('--fs', ((c.ui && c.ui.font_size) || 13) + 'px');
}

/* ---------------- điều hướng ---------------- */
function go(view) {
  S.view = view;
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === view));
  ['contests', 'accounts', 'proxies', 'scan', 'settings', 'exam'].forEach(v => {
    const el = $('#view-' + v);
    if (el) el.classList.toggle('hidden', v !== view);
  });
  if (view === 'contests') renderContests();
  if (view === 'accounts') renderAccounts();
  if (view === 'proxies') loadProxies();
  if (view !== 'exam') S._openSeq = (S._openSeq || 0) + 1;
  if (view === 'scan') {
    const sb = $('#scan-body');
    if (sb && !sb.children.length) {
      sb.innerHTML = '<div class="empty">Bấm “Quét ngay” để tìm cuộc thi mới.</div>';
    }
  }
  if (view === 'settings') fillSettings();
}

/* ---------------- danh sách cuộc thi ---------------- */
function renderContests() {
  const g = $('#contest-grid');
  if (!g) return;                            // node bị bỏ/đổi tên: không sập app
  if (!Array.isArray(S.contests)) S.contests = [];
  // server trả null/[] cho statuses/accounts ⇒ mọi `S.status[k]` ném TypeError
  if (!S.status || typeof S.status !== 'object') S.status = {};
  if (!Array.isArray(S.accounts)) S.accounts = [];
  // Mảng lẫn phần tử null (file data hỏng) ⇒ `c.key` ném TypeError ⇒ cả tab
  // cuộc thi trắng. Lọc 1 lần ở đây cho mọi nơi đọc S.contests.
  S.contests = S.contests.filter(c => c && c.key);
  if (!S.contests.length) {
    // phân biệt RÕ: chưa có cuộc thi nào (thật) ≠ app lỗi tải
    g.innerHTML = S._contestsLoaded
      ? '<div class="empty">Chưa có cuộc thi nào — vào tab <b>Quét cuộc thi mới</b> để tìm, hoặc thêm từ kết quả quét.</div>'
      : '<div class="empty">Chưa tải được danh sách cuộc thi.</div>';
    return;
  }

  // sắp xếp: còn hạn (gần hạn trước) → hết hạn → chưa rõ
  const ORDER = { soon: 0, active: 1, expired: 2, unknown: 3 };
  const list = S.contests.slice().sort((a, b) => {
    const sa = (S.status[a.key] || {}), sb = (S.status[b.key] || {});
    const oa = ORDER[sa.state] != null ? ORDER[sa.state] : 3;
    const ob = ORDER[sb.state] != null ? ORDER[sb.state] : 3;
    if (oa !== ob) return oa - ob;
    // cùng nhóm: hạn nào tới trước thì lên trước
    const da = sa.deadline ? Date.parse(sa.deadline) : Infinity;
    const db = sb.deadline ? Date.parse(sb.deadline) : Infinity;
    return da - db;
  });

  g.innerHTML = list.map(c => {
    const accs = S.accounts.filter(a => a && a.contest === c.key);
    const badge = String(c.name || c.key || '?').split(' ').map(w => w[0] || '').join('').slice(0, 2).toUpperCase();
    const st = S.status[c.key] || { state: 'unknown' };
    const state = st.state || 'unknown';
    const label = { active: 'Còn hạn', soon: 'Sắp hết hạn', expired: 'Hết hạn', unknown: 'Chưa rõ hạn' }[state]
      || esc(state);   // server trả state lạ ⇒ hiện chính state, không phải "undefined"
    const noRound = state === 'unknown' && /chưa mở|chưa rõ|không đọc|không đăng nhập/i.test(String(st.detail || ''));
    if (noRound) { /* hiện chữ giải thích thay vì "Hạn: —" */ }
    const dl = st.deadline_text ? `Hạn: ${st.deadline_text}`
             : noRound ? `⏳ ${st.detail}` : 'Hạn: —';
    const cd = st.deadline ? countdownText(st.deadline) : '';
    const extra = st.detail && !noRound ? st.detail : '';
    return `<div class="ccard${state === 'expired' ? ' is-expired' : ''}">
      <div class="ccard-top">
        <div class="ccard-badge">${esc(badge)}</div>
        <div style="flex:1;min-width:0">
          <h3>${esc(c.name)}</h3>
          <div class="ccard-host">${esc(c.origin)}</div>
        </div>
        <span class="pill ${state === 'expired' ? 'err' : state === 'soon' ? 'warn' : state === 'active' ? 'ok' : ''}">${label}</span>
      </div>
      <div class="ccard-dl">
        <span>${esc(dl)}</span>
        ${cd ? `<span class="cd${state === 'expired' ? ' over' : ''}" data-cd="${esc(st.deadline)}">${esc(cd)}</span>` : ''}
      </div>
      <div class="ccard-meta">
        ${st.left ? `<span class="pill ${/hết|đủ/.test(st.left) ? 'err' : ''}">${esc(st.left)}</span>` : ''}
        ${c.added ? '<span class="pill warn">thêm từ quét</span>' : `<span class="pill">${accs.length} tài khoản</span>`}
        ${c.has_essay ? '<span class="pill warn">có tự luận</span>' : (c.added ? '' : '<span class="pill">trắc nghiệm</span>')}
        ${c.added ? '<span class="pill">chưa tự động</span>'
                  : (c.has_account ? '<span class="pill">cần mật khẩu</span>' : '<span class="pill ok">không cần tài khoản</span>')}
      </div>
      <p class="ccard-note">${esc(c.notes)}${extra ? `<br><span class="mini" style="color:var(--fg3)">${esc(extra)}</span>` : ''}</p>
      ${c.added ? '<p class="mini" style="color:var(--warn);margin:-2px 0 8px">'
                 + 'Cuộc thi này mới được thêm từ kết quả quét — app chưa tự đăng nhập / lấy đề / nộp bài được. '
                 + 'Muốn làm bài tự động thì cần bộ xử lý riêng cho trang này (chưa có).</p>' : ''}
      <div class="ccard-foot">
        ${c.added
          ? (c.origin
              ? `<button class="btn primary" data-open="${esc(c.origin)}">↗ Mở trang thi</button>
                 <button class="btn danger" data-delc="${esc(c.key)}" data-delname="${esc(c.name)}">Xoá</button>`
              : `<button class="btn" disabled>Chưa có địa chỉ trang</button>
                 <button class="btn danger" data-delc="${esc(c.key)}" data-delname="${esc(c.name)}">Xoá</button>`)
          : `<button class="btn primary" data-exam="${esc(c.key)}"${
               state === 'expired' ? ' disabled'
                 : (/hết|đủ/.test(st.left || '') ? ' disabled' : '')}>${
               state === 'expired' ? 'Đã hết hạn'
                 : (/hết|đủ/.test(st.left || '') ? 'Hết lượt' : 'Làm bài')}</button>
             <button class="btn" data-addacc="${esc(c.key)}">+ Tài khoản</button>`}
      </div>
    </div>`;
  }).join('');

  // chống bấm đôi: BHTG POST /attempts mỗi lần bấm => đốt 2/3 lượt thi tuần
  $$('[data-exam]').forEach(b => b.onclick = () => {
    if (S._starting) return;
    S._starting = true;
    // .catch: startExam reject (backend chết) trước đây là unhandled rejection
    Promise.resolve(startExam(b.dataset.exam))
      .catch(e => toast('không mở được đề: ' + (e && e.message || e), 'err'))
      .finally(() => { S._starting = false; });
  });
  $$('[data-addacc]').forEach(b => b.onclick = () => openAccModal(null, b.dataset.addacc));
  // fire-and-forget: reject phải hiện toast, không để unhandled rejection
  $$('[data-open]').forEach(b => b.onclick = () =>
    BRIDGE.call('open_external', b.dataset.open)
      .catch(e => toast('không mở được trang: ' + (e && e.message || e), 'err')));
  $$('[data-delc]').forEach(b => b.onclick = () =>
    removeContest(b.dataset.delc, b.dataset.delname)
      .catch(e => toast('không xoá được: ' + (e && e.message || e), 'err')));
  startTicker();
}

async function loadStatus(force) {
  const btn = $('#btn-refresh-contests');
  if (btn) { btn.disabled = true; btn.classList.add('busy'); }
  const seq = (S._statusSeq = (S._statusSeq || 0) + 1);
  let r;
  try {
    r = await BRIDGE.call('contests_status', !!force);
  } catch (e) {
    r = { ok: false, statuses: {}, error: 'mất kết nối: ' + (e && e.message) };
  } finally {
    // Nút này DÙNG CHUNG với refreshContests(). Bật lại ở đây trong lúc "Làm
    // mới" đang chạy = nút bấm được nhưng không có tác dụng.
    if (btn && !S._refreshing) { btn.disabled = false; btn.classList.remove('busy'); }
  }
  // Hai lần gọi chồng nhau (boot + "Làm mới"): kết quả CŨ về sau không được
  // ghi đè hạn MỚI — trước đây card nhảy về "Chưa rõ hạn" và nút "Làm bài"
  // bật lại cho cuộc thi đã đóng.
  if (seq !== S._statusSeq) return r;
  // `statuses:{}` (mất mạng) KHÔNG được xoá hạn đang hiển thị.
  if (r && r.ok && r.statuses && typeof r.statuses === 'object' && Object.keys(r.statuses).length) {
    S.status = r.statuses;
    if (r.order && Array.isArray(r.order) && Array.isArray(S.contests) && r.order.length === S.contests.length) {
      S.contests.sort((a, b) => r.order.indexOf(a.key) - r.order.indexOf(b.key));
    }
    const age = $('#status-age');
    if (age && r.checkedAt) {
      const d = new Date(r.checkedAt * 1000);
      age.textContent = 'cập nhật ' + d.toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' })
        + (r.cached ? ' (kết quả lưu tạm)' : '');
    }
    renderContests();
  }
  return r;
}

/* ---------------- tài khoản ---------------- */
function renderAccounts() {
  const w = $('#account-list');
  if (!w) return;
  if (!Array.isArray(S.accounts)) S.accounts = [];
  S.accounts = S.accounts.filter(a => a && typeof a === 'object');
  if (!S.accounts.length) {
    w.innerHTML = '<div class="empty">Chưa có tài khoản. Bấm “+ Thêm tài khoản”.</div>';
    return;
  }
  w.innerHTML = S.accounts.map(a => {
    const c = contestByKey(a.contest);
    const ident = a.phone || a.email || a.cccd || '—';
    return `<div class="acc-row">
      <div class="acc-main">
        <div class="acc-name">${esc(a.label || ident)}
          <span class="pill">${esc(c.name ? String(c.name).split('—')[0].trim() : a.contest)}</span>
          ${a.proxy ? '<span class="pill ok">proxy</span>' : '<span class="pill">IP máy</span>'}
        </div>
            <div class="acc-meta">${esc(ident)}${a.proxyMasked ? ' · ' + esc(a.proxyMasked) : ''}</div>
      </div>
      <div class="acc-actions">
        <button class="btn" data-login="${esc(a.id)}">Đăng nhập</button>
        <button class="btn" data-edit="${esc(a.id)}">Sửa</button>
        <button class="btn danger" data-del="${esc(a.id)}">Xoá</button>
      </div>
    </div>`;
  }).join('');
  $$('[data-login]').forEach(b => b.onclick = () => doLogin(b.dataset.login, b));
  // `data-login` dựng ĐỘNG nên `checkDoorways()` lúc boot không thấy được; nếu
  // template đổi tên attribute thì nút Đăng nhập thành nút chết mà không ai
  // báo. Đối chiếu số nút với số tài khoản vừa render.
  const logins = $$('[data-login]').length;
  if (logins < S.accounts.length) {
    const m = `thiếu nút Đăng nhập (${logins}/${S.accounts.length})`;
    console.error('[ui] ' + m);
    toast(m, 'err');
  }
  $$('[data-edit]').forEach(b => b.onclick = () => openAccModal(b.dataset.edit));
  $$('[data-del]').forEach(b => b.onclick = async () => {
    if (!confirm('Xoá tài khoản này?')) return;
    // reject trước đây làm handler chết im lặng: user bấm Xoá, không có gì xảy ra
    const r = await BRIDGE.call('delete_account', b.dataset.del)
      .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
    if (r && r.ok) { await loadAccounts(); renderAccounts(); toast('Đã xoá', 'ok'); }
    else toast((r && r.error) || 'không xoá được', 'err');
  });
}

async function loadAccounts() {
  const r = await BRIDGE.call('accounts').catch(e => ({
    ok: false, accounts: [], error: (e && e.message) || String(e),
  }));
  // Backend chết: GIỮ danh sách cũ, đừng xoá sạch UI thành "Chưa có tài khoản"
  // (người dùng tưởng mất hết dữ liệu).
  if (r && Array.isArray(r.accounts)) S.accounts = r.accounts.filter(a => a && typeof a === 'object');
  return S.accounts;
}

/* CAPTCHA hiện riêng; app giữ nguyên thao tác đang làm. Cookie chỉ qua RAM. */
async function offerVerify(r, accId, resume) {
  const url = (r && r.url) || '';
  const msg = (r && r.msg) || 'trang thi yêu cầu xác minh người thật';
  if (!url) { toast(msg, 'err'); return false; }
  const o = await BRIDGE.call('open_verify', accId, url)
    .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (!o || !o.ok) { toast('không mở được xác minh: ' + ((o && o.error) || 'lỗi'), 'err'); return false; }
  const wrap = $('#modal-verify');
  if (!wrap) { toast('thiếu giao diện xác minh', 'err'); return false; }
  const dialog = wrap.querySelector('.modal-body');
  if (dialog && !$('#verify-msg')) {
    const note = document.createElement('p');
    note.id = 'verify-msg'; note.className = 'mini';
    note.textContent = 'Giải CAPTCHA ở cửa sổ nhỏ rồi bấm Tiếp tục.';
    dialog.appendChild(note);
  }
  wrap.classList.remove('hidden');
  setText('#verify-msg', 'Giải CAPTCHA ở cửa sổ nhỏ rồi bấm Tiếp tục. App sẽ tiếp tục thao tác.');
  return new Promise(resolve => {
    let busy = false;
    const button = document.createElement('button');
    button.className = 'btn primary'; button.textContent = 'Tiếp tục';
    const footer = wrap.querySelector('.modal-foot');
    if (footer) {
      footer.replaceChildren();
      const cancel = document.createElement('button'); cancel.className = 'btn'; cancel.textContent = 'Đóng';
      cancel.onclick = () => { wrap.classList.add('hidden'); resolve(false); };
      footer.append(cancel, button);
    }
    button.onclick = async () => {
      if (busy) return;
      busy = true; button.disabled = true; button.textContent = 'Đang kiểm tra…';
      try {
        const done = await BRIDGE.call('finish_verify', accId);
        if (!done || !done.ok) { setText('#verify-msg', (done && done.error) || 'Xác minh chưa xong.'); return; }
        wrap.classList.add('hidden');
        toast(done.msg || 'Đã xác minh.', 'ok');
        await loadAccounts();
        const resumed = typeof resume === 'function' ? await resume() : true;
        if (resumed !== false) resolve(true);
      } catch (e) {
        setText('#verify-msg', 'Chưa xác nhận được: ' + ((e && e.message) || e));
      } finally {
        busy = false; button.disabled = false; button.textContent = 'Tiếp tục';
      }
    };
    const x = $('#modal-verify-x');
    const oldX = x && x.onclick;
    if (x) x.onclick = () => { if (oldX) oldX(); resolve(false); };
  });
}

async function doLogin(id, btn) {
  if (!btn || btn.dataset.busy) return;      // 2 click = 2 phiên đăng nhập
  btn.dataset.busy = '1';
  const old = btn.textContent;
  btn.disabled = true; btn.innerHTML = '<span class="spin"></span>';
  // try/finally: nếu BRIDGE.call throw, nút phải được trả lại — không có
  // finally thì nút kẹt "quay vòng" vĩnh viễn và user không đăng nhập lại được.
  try {
    const r = await BRIDGE.call('login', id);
    if (!r) throw new Error('bộ xử lý trả về rỗng');
    if (r.need_verify) {
      await offerVerify(r, id, async () => {
        const retry = await BRIDGE.call('login', id);
        if (!retry || !retry.ok) throw new Error((retry && retry.msg) || 'đăng nhập chưa thành công');
        toast(retry.msg || 'Đăng nhập xong.', 'ok');
        return true;
      });
      return;
    }
    toast(r.msg || (r.ok ? 'OK' : 'lỗi'), r.ok ? 'ok' : 'err');
    await loadAccounts();
  } catch (e) {
    toast('lỗi đăng nhập: ' + (e && e.message || e), 'err');
  } finally {
    delete btn.dataset.busy;
    btn.disabled = false; btn.textContent = old;
  }
}

/* ---------------- modal tài khoản ---------------- */
const EXTRA_FIELDS = {
  fullName: { label: 'Họ và tên', type: 'text' },
  cccd: { label: 'Số CCCD', type: 'text' },
  email: { label: 'Email', type: 'text' },
  unit: { label: 'Đơn vị / Nơi cư trú', type: 'text' },
  round: { label: 'Kỳ thi', type: 'select', opts: [
    ['thi-trac-nghiem-atgt-thang-11-2026', 'Tháng 11 (02/11 – 06/12)'],
    ['thi-trac-nghiem-atgt-thang-10-2026', 'Tháng 10 (đã đóng)'],
    ['thi-trac-nghiem-atgt-thang-9-2026', 'Tháng 9 (đã đóng)'],
  ] },
};

function openAccModal(editId, presetContest) {
  // thiếu bất kỳ node nào của modal ⇒ chỉ hỏng modal, không sập app
  const root = $('#modal-acc'), sel = $('#acc-contest');
  if (!root || !sel) { toast('Giao diện thiếu khối tài khoản — cần tải lại app', 'err'); return; }
  S.editing = editId || null;
  const a = editId ? accById(editId) : null;
  if ($('#modal-acc-title')) $('#modal-acc-title').textContent = a ? 'Sửa tài khoản' : 'Thêm tài khoản';
  sel.innerHTML = (S.contests || []).map(c =>
    `<option value="${esc(c.key)}">${esc(c.name)}</option>`).join('');
  const key = (a && a.contest) || presetContest || (S.contests[0] || {}).key;
  sel.value = key;
  if ($('#acc-label')) $('#acc-label').value = (a && a.label) || '';
  const px = $('#acc-proxy');
  if (px) {
    px.value = '';
    px.type = 'password';
    px.placeholder = 'Chỉ nhập khi muốn đổi proxy ngoài kho';
    px.dataset.edited = '0';
  }
  if ($('#proxy-result')) $('#proxy-result').textContent = '';
  S._accData = a ? Object.assign({}, a) : {};
  renderAccFields();               // vẽ ngay (dùng cache nếu có)
  fillProxyPicker(a && a.proxy);
  root.classList.remove('hidden');
  // rồi lấy form thật (trường bắt buộc + danh sách kỳ) từ server
  const formP = S._formSeq = (S._formSeq || 0) + 1;
  loadForm(key).then(() => {
    const changed = !$('#acc-contest') || $('#acc-contest').value !== key || formP !== S._formSeq;
    if (changed) return;
    // Giữ dữ liệu user đã gõ; giữ lựa chọn proxy hiện tại.
    $$('#acc-fields [data-f]').forEach(el => {
      if (String(el.value || '').trim()) S._accData[el.dataset.f] = el.value;
    });
    renderAccFields();
    fillProxyPicker(($('#acc-proxy-pick') || {}).value || (a && a.proxy));
  }).catch(() => {});   // form lỗi: modal vẫn dùng được với cache
}

/* đổ danh sách proxy trong kho vào select của modal */
function fillProxyPicker(current) {
  const sel = $('#acc-proxy-pick');
  if (!sel) return;
  const inp = $('#acc-proxy');
  const cur = (current != null ? current : (inp ? inp.value : '')) || '';
  let html = '<option value="">— Không dùng proxy (IP máy) —</option>';
  (S.proxies || []).forEach(p => {
    const tag = p.alive === true ? '● sống' : p.alive === false ? '○ chết' : '· chưa test';
    html += `<option value="${esc(p.id)}"${p.id === cur ? ' selected' : ''}>` +
      `${esc(p.masked)}  [${tag}]${p.usedBy && p.usedBy.length ? ' · ' + p.usedBy.length + ' tk' : ''}</option>`;
  });
  if (cur && !(S.proxies || []).some(p => p.id === cur)) {
    const m = ((S.accounts || []).find(x => x.customProxy && x.proxy === cur) || {}).proxyMasked;
    html += `<option value="${esc(cur)}" selected>${m ? esc(m) : 'Proxy ngoài kho'} (giữ nguyên)</option>`;
  }
  sel.innerHTML = html;
}

function renderAccFields() {
  const sel = $('#acc-contest');
  if (!sel) return;
  const key = sel.value;
  const c = contestByKey(key) || {};
  const a = S._accData || {};
  const form = S._forms[key] || {};
  const req = new Set(arrs(form.required).map(String));
  const rounds = arrs(form.rounds).filter(r => r && typeof r === 'object');

  // [] là truthy → phải kiểm tra ĐỘ DÀI, nếu không form rỗng sẽ nuốt luôn
  // c.login_fields (các trường thật của cuộc thi)
  const _fl = arrs(form.login_fields).filter(f => f && typeof f === 'object');
  let fields = (_fl.length ? _fl : arrs(c.login_fields).filter(f => f && typeof f === 'object')).slice();
  // ATGT: các trường nộp bài không nằm trong login_fields của vài adapter
  // Cuộc thi thêm từ quét: chưa có adapter nên không biết cần đăng nhập bằng gì.
  // Cho user tự nhập SĐT/email + mật khẩu (nhiều trang đề dùng SĐT), để sau này
  // viết adapter có sẵn dữ liệu.
  if (c.added && !fields.length) {
    fields = [
      { name: 'phone', label: 'Số điện thoại', type: 'tel' },
      { name: 'email', label: 'Email (nếu có)', type: 'email' },
      { name: 'password', label: 'Mật khẩu', type: 'password' },
    ];
  }
  if (key === 'atgt') {
    [['fullName', 'Họ và tên', 'text'], ['cccd', 'Số CCCD', 'text'],
     ['unit', 'Đơn vị / Nơi cư trú', 'text']].forEach(([n, l, t]) => {
      if (!fields.some(f => f.name === n)) fields.push({ name: n, label: l, type: t });
    });
    // email không bắt buộc nhưng vẫn cho nhập
    if (!fields.some(f => f.name === 'email')) {
      fields.push({ name: 'email', label: 'Email', type: 'email' });
    }
  }
  // trường kỳ thi: dùng rounds dò được, không hard-code.
  // Nếu rounds rỗng (dò lỗi mạng) → select rỗng → acc.round='' → ATGT có
  // required=['round'] → KHÔNG lưu được tài khoản. Fallback về EXTRA_FIELDS.
  if (arrs(form.auto_fields).includes('round')) {
    const cur = a.round || form.current || (rounds.find(r => r.running) || {}).value || '';
    const opts = rounds.length
      ? rounds.map(r => [r.value, r.label + (r.state === 'expired' ? '  ✕ hết hạn' : '')])
      : (cur ? [[cur, cur]]
             : (EXTRA_FIELDS.round ? EXTRA_FIELDS.round.opts : []));
    fields = fields.filter(f => f.name !== 'round');
    // dò kỳ thất bại → select trống, user bế tắc: phải nói RÕ phải làm gì
    const hint = (!rounds.length && !opts.length)
      ? 'Chưa dò được kỳ thi — vào tab Cuộc thi bấm "Làm mới hạn" rồi mở lại.'
      : '';
    fields.push({ name: 'round', label: 'Kỳ thi', type: 'select', opts, hint });
  }
  if (arrs(form.auto_fields).includes('weekNo')) {
    const cur = a.weekNo || form.current || '';
    fields = fields.filter(f => f.name !== 'weekNo');
    fields.push({
      name: 'weekNo', label: 'Tuần thi (tự điền)', type: 'select',
      opts: rounds.length ? rounds.map(r => [r.value, r.label])
                          : (cur ? [[cur, 'Tuần ' + cur]] : [['', '— server chưa mở tuần mới —']]),
    });
  }

  const seen = new Set();
  let html = '';
  fields.forEach(f => {
    if (seen.has(f.name)) return;
    seen.add(f.name);
    const val = f.type === 'password' && a.id ? '' : a[f.name] != null ? a[f.name] : (f.type === 'select' && f.opts && f.opts[0] ? f.opts[0][0] : '');
    const star = req.has(f.name) ? ' <span class="req-star" title="bắt buộc">*</span>' : '';
    if (f.type === 'select') {
      html += `<div class="field"><label>${esc(f.label)}${star}</label><select data-f="${esc(f.name)}">` +
        (f.opts || []).map(([v, t]) =>
          `<option value="${esc(v)}"${String(val) === String(v) ? ' selected' : ''}>${esc(t)}</option>`).join('') +
        '</select>' + (f.hint ? `<div class="mini" style="color:var(--err)">${esc(f.hint)}</div>` : '') + '</div>';
    } else {
      html += `<div class="field"><label>${esc(f.label)}${star}</label>
        <input type="${esc(f.type || 'text')}" data-f="${esc(f.name)}" value="${esc(val)}"
               placeholder="${esc(f.type === 'password' ? 'để trống = giữ mật khẩu cũ' : '')}"></div>`;
    }
  });
  if ($('#acc-fields')) $('#acc-fields').innerHTML = html;

  // gợi ý thông tin cần có
  const need = (form.required || []).map(n => {
    const f = fields.find(x => x.name === n);
    return f ? f.label : n;
  });
  const hint = $('#acc-need-hint');
  if (hint) {
    hint.innerHTML = need.length
      ? 'Cần điền: <b>' + need.map(esc).join(' · ') + '</b>'
      : '';
  }
}

/* lấy mô tả form (trường bắt buộc + kỳ) của cuộc thi, có cache */
async function loadForm(key) {
  if (S._forms[key]) return S._forms[key];
  const r = await BRIDGE.call('contest_form', key).catch(() => null);
  // KHÔNG chỉ cache khi r.ok: `contest_form` trả ok=false khi dò kỳ thi lỗi
  // mạng (app_web.py:869, envelope đúng) — nhưng `required`/`login_fields` là
  // metadata TĨNH của adapter, không phụ thuộc mạng. Bỏ qua chúng ⇒ validate
  // "còn thiếu" rơi về required=[] ⇒ lưu được tài khoản thiếu mật khẩu.
  if (r && (r.ok || Array.isArray(r.required) || Array.isArray(r.login_fields))) S._forms[key] = r;
  return S._forms[key] || {};
}

onEv('#acc-contest', 'change', async () => {
  S._accData = {};
  const el = $('#acc-contest');
  if (!el) return;
  await loadForm(el.value);
  renderAccFields();
});
/* Chọn bằng id từ kho; chỉ ô nhập tay mới chứa URL có mật khẩu. */
onEv('#acc-proxy-pick', 'change', () => {
  const pr = $('#proxy-result'); if (pr) pr.textContent = '';
});
onEv('#acc-proxy', 'input', () => {
  const px = $('#acc-proxy');
  if (!px) return;
  px.dataset.edited = '1';
  if ($('#acc-proxy-pick')) $('#acc-proxy-pick').value = '';
});
on('#btn-add-acc', () => openAccModal(null));
const _closeAcc = () => { const m = $('#modal-acc'); if (m) m.classList.add('hidden'); };
on('#modal-acc-x', _closeAcc);
on('#modal-acc-cancel', _closeAcc);

on('#btn-test-proxy', async () => {
  const inp = $('#acc-proxy'), el = $('#proxy-result');
  if (!inp || !el) return;
  const p = String(inp.value || '').trim();
  if (!p) { el.textContent = 'Ô này trống: proxy đang được chọn theo danh sách phía trên, không phải chuỗi mật khẩu.'; return; }
  el.innerHTML = '<span class="spin"></span> đang kiểm tra…';
  try {
    const r = await BRIDGE.call('test_proxy', p);
    if (!r) throw new Error('bộ xử lý trả về rỗng');
    el.textContent = r.ok ? `OK — IP thoát: ${r.ip}` : `Lỗi: ${r.error || 'không kết nối được'}`;
    el.style.color = r.ok ? 'var(--ok)' : 'var(--err)';
  } catch (e) {
    el.textContent = 'Lỗi kiểm tra: ' + (e && e.message || e);
    el.style.color = 'var(--err)';
  }
});

on('#modal-acc-save', async () => {
  // Bấm 2 lần = 2 lần save_account. Lần 2 chạy khi lần 1 chưa trả về ⇒ backend
  // thấy acc KHÔNG có id (S.editing=null) ⇒ TẠO TÀI KHOẢN THỨ HAI trùng.
  // `disabled` không đủ: await loadForm() ở dưới giữ handler sống khá lâu.
  if (S._savingAcc) return;
  S._savingAcc = true;
  const saveBtn = $('#modal-acc-save');
  const saveLbl = saveBtn ? saveBtn.textContent : '';
  if (saveBtn) { saveBtn.disabled = true; saveBtn.textContent = 'đang lưu…'; }
  try {
  const cSel = $('#acc-contest'), lIn = $('#acc-label'), pPick = $('#acc-proxy-pick'), pIn = $('#acc-proxy');
  if (!cSel || !lIn || !pPick || !pIn) { toast('Giao diện thiếu khối tài khoản — cần tải lại app', 'err'); return; }
  const acc = Object.assign({}, S._accData, {
    contest: cSel.value,
    label: lIn.value.trim(),
    proxy: pPick.value || '',
    proxy_url: pIn.dataset.edited === '1' ? pIn.value.trim() : '',
    clear_proxy: !pPick.value
                 && !(pIn.value.trim() && pIn.dataset.edited === '1')
                 && !(S._accData && S._accData.customProxy),
  });
  if (S.editing) acc.id = S.editing;
  $$('#acc-fields [data-f]').forEach(el => {
    const v = el.value;
    if (el.dataset.f === 'password' && !v) return;   // để trống = giữ cũ
    acc[el.dataset.f] = v;
  });

  // chặn lưu khi thiếu trường bắt buộc của cuộc thi.
  // PHẢI await loadForm: nếu user bấm "Lưu" trước khi contest_form trả về,
  // S._forms[contest] là undefined → required=[] → validate bị BỎ QUA hoàn toàn
  const form = await loadForm(acc.contest);
  const need = (form.required || []).filter(n => {
    if (n === 'password' && S.editing && !String(acc.password || '').trim()) {
      // đang sửa + đã có mật khẩu cũ -> coi như đủ
      const old = accById(S.editing) || {};
      return !old.hasPassword && !String(old.password || '').trim();
    }
    return !String(acc[n] == null ? '' : acc[n]).trim();
  });
  if (need.length) {
    const LBL = { phone: 'Số điện thoại', email: 'Email', password: 'Mật khẩu',
                  round: 'Kỳ thi', fullName: 'Họ và tên', cccd: 'Số CCCD',
                  unit: 'Đơn vị / Nơi cư trú', label: 'Tên gợi nhớ' };
    const lbl = need.map(n => {
      const f = (form.login_fields || []).find(x => x.name === n);
      return (f && f.label) || LBL[n] || n;
    });
    // chỉ đích danh + tô đỏ + cuộn tới: toast trơn thì người dùng không biết
    // ô nào ở đâu, nhất là modal đang cuộn xuống
    need.forEach(n => {
      const el = document.querySelector(`#acc-fields [data-f="${CSS.escape(n)}"]`);
      if (!el) return;
      el.style.borderColor = 'var(--err)';
      el.addEventListener('input', () => { el.style.borderColor = ''; }, { once: true });
    });
    const first = document.querySelector(`#acc-fields [data-f="${CSS.escape(need[0])}"]`);
    if (first) {
      first.scrollIntoView({ block: 'center', behavior: 'smooth' });
      if (first.focus) first.focus();
    }
    toast('Còn thiếu: ' + lbl.join(', '), 'err');
    return;
  }

  const r = await BRIDGE.call('save_account', acc)
    .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (!r || !r.ok) { toast((r && r.error) || 'không lưu được', 'err'); return; }
  const m = $('#modal-acc'); if (m) m.classList.add('hidden');
  delete S._forms[acc.contest];           // lần sau lấy lại kỳ mới
  await loadAccounts(); renderAccounts(); renderContests();
  await loadProxies();
  toast('Đã lưu tài khoản', 'ok');
  } finally {
    S._savingAcc = false;
    if (saveBtn) { saveBtn.disabled = false; saveBtn.textContent = saveLbl; }
  }
});

/* ---------------- cài đặt ---------------- */
function fillSettings() {
  const c = S.cfg || {}, p = c.provider || {}, u = c.ui || {};
  $$('#seg-theme button').forEach(b => b.classList.toggle('active', b.dataset.themeVal === (c.theme || 'dark')));
  $$('#swatches button').forEach(b => b.classList.toggle('active', b.dataset.accent === (c.accent || '#4C8DFF')));
  const fs = $('#rng-fs'), fsv = $('#fs-val'), base = $('#ai-base'), key = $('#ai-key'),
        model = $('#ai-model'), temp = $('#rng-temp'), tempv = $('#temp-val');
  if (fs) fs.value = u.font_size || 13;
  if (fsv) fsv.textContent = (u.font_size || 13) + 'px';
  if (base) base.value = p.base_url || '';
  if (key) {
    key.value = '';
    key.placeholder = p.hasApiKey ? 'đã lưu — để trống nếu không đổi' : 'sk-... (để trống nếu không cần)';
  }
  if (model) model.value = p.model || '';
  if (temp) temp.value = p.temperature != null ? p.temperature : 0.7;
  if (tempv) tempv.textContent = (p.temperature != null ? p.temperature : 0.7).toFixed(2);
}

/* Lưu NGAY khi đổi giao diện/cỡ chữ (debounce 400ms) — trước đây chỉ lưu khi
   bấm "Lưu cài đặt", nên chọn xong thoát app là mất, tưởng app không nhớ. */
let _cfgTimer = null;
let _cfgWarned = false;
function saveUiSoon() {
  clearTimeout(_cfgTimer);
  _cfgTimer = setTimeout(() => {
    BRIDGE.call('save_config', {
      theme: S.cfg.theme, accent: S.cfg.accent,
      ui: { font_size: (S.cfg.ui && S.cfg.ui.font_size) || 13 },
    }).catch(e => ({ ok: false, error: (e && e.message) || String(e) }))
      .then(r => {
        // applyTheme() đã đổi giao diện TRƯỚC khi ghi ⇒ lỗi ghi = mất cài đặt
        // mà không dấu vết. Phải báo, nhưng chỉ báo 1 lần cho cả chuỗi kéo.
        if (r && r.ok) { _cfgWarned = false; return; }
        if (_cfgWarned) return;
        _cfgWarned = true;
        toast('không lưu được giao diện: ' + ((r && r.error) || 'lỗi không rõ'), 'err');
      });
  }, 400);
}
onEv('#seg-theme', 'click', e => {
  const b = e.target.closest('button[data-theme-val]'); if (!b) return;
  S.cfg.theme = b.dataset.themeVal; applyTheme(); fillSettings(); saveUiSoon();
});
onEv('#swatches', 'click', e => {
  const b = e.target.closest('button[data-accent]'); if (!b) return;
  S.cfg.accent = b.dataset.accent; applyTheme(); fillSettings(); saveUiSoon();
});
const rngFs = $('#rng-fs');
if (rngFs) rngFs.oninput = e => {
  const v = +e.target.value; S.cfg.ui = S.cfg.ui || {}; S.cfg.ui.font_size = v;
  if ($('#fs-val')) $('#fs-val').textContent = v + 'px';
  applyTheme(); saveUiSoon();
};

/* Esc hoặc bấm ra nền để đóng modal (người dùng quen vậy, nút ✕ 15px khó thấy) */
/* Đóng modal phải HUỶ luôn hộp chọn tài khoản đang chờ: trước đây Esc chỉ ẩn
   modal, promise của pickAccount() không bao giờ settle ⇒ `_openQueued` treo
   vĩnh viễn ⇒ mọi lần bấm "Làm bài" sau đó không có gì xảy ra. */
function closeModals() {
  $$('.modal-wrap').forEach(w => w.classList.add('hidden'));
  const pick = S._pickDone;
  if (pick) { S._pickDone = null; pick({ err: 'cancel' }); }
}
document.addEventListener('keydown', e => {
  if (e.key !== 'Escape') return;
  closeModals();
});
$$('.modal-wrap').forEach(w => {
  w.addEventListener('mousedown', e => { if (e.target === w) closeModals(); }, { once: false });
});
onEv('#rng-temp', 'input', e => {
  if ($('#temp-val')) $('#temp-val').textContent = (+e.target.value).toFixed(2);
});

on('#btn-load-models', async () => {
  const b = $('#btn-load-models');
  b.disabled = true; b.textContent = 'đang tải…';
  let r;
  try {
    await saveProvider(false);
    r = await BRIDGE.call('ai_models');
  } catch (e) {
    toast(aiErr(e && e.message || 'không tải được danh sách mô hình'), 'err');
    return;
  } finally {
    b.disabled = false; b.textContent = 'Tải danh sách';
  }
  if (!r || !r.ok) { toast(aiErr((r && r.error) || 'không tải được danh sách mô hình'), 'err'); return; }
  const sel = $('#ai-model-list');
  if (!sel) return;
  sel.innerHTML = (Array.isArray(r.models) ? r.models : []).map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');
  sel.classList.remove('hidden');
  const modelIn = $('#ai-model');
  if (modelIn) {
    sel.value = modelIn.value;
    sel.onchange = () => { modelIn.value = sel.value; };
  }
  toast(`Có ${r.count} model`, 'ok');
});

on('#btn-test-ai', async () => {
  const b = $('#btn-test-ai'); b.disabled = true; b.textContent = 'đang kiểm tra…';
  // finally: nếu saveProvider/ai_write throw mà không có finally thì nút kẹt
  // "đang kiểm tra…" vĩnh viễn.
  try {
    await saveProvider(false);
    const r = await BRIDGE.call('ai_write', 'Trả lời đúng một chữ: OK', 'Bạn là trợ lý kiểm tra kết nối.');
    const st = $('#ai-state');
    if (r && r.ok) { if (st) { st.className = 'pill ok'; st.textContent = 'kết nối OK'; } toast('AI phản hồi: ' + String(r.text || '').slice(0, 60), 'ok'); }
    else { if (st) { st.className = 'pill err'; st.textContent = 'lỗi'; } toast(aiErr(r && r.text), 'err'); }
  } catch (e) {
    toast('lỗi kiểm tra AI: ' + (e && e.message || e), 'err');
  } finally {
    b.disabled = false; b.textContent = 'Kiểm tra kết nối';
  }
});

function providerPatch() {
  const val = sel => { const el = $(sel); return el ? el.value : ''; };
  const p = {
    base_url: val('#ai-base').trim(),
    model: val('#ai-model').trim(),
    temperature: +val('#rng-temp') || 0,
  };
  const k = val('#ai-key').trim();
  if (k) p.api_key = k;
  return p;
}
async function saveProvider(showToast) {
  // .catch: BRIDGE.call reject (backend chết) trước đây làm cả onclick chết
  // không thông báo, nút "Tải danh sách"/"Kiểm tra" kẹt.
  const r = await BRIDGE.call('save_config', { provider: providerPatch() }).catch(e => ({
    ok: false, error: (e && e.message) || String(e),
  }));
  if (r && r.ok) { S.cfg = r.config || S.cfg; if (showToast) toast('Đã lưu cài đặt', 'ok'); }
  else if (showToast) toast((r && r.error) || 'không lưu được cài đặt', 'err');
  return !!(r && r.ok);
}

on('#btn-save-cfg', async () => {
  const fsEl = $('#rng-fs');
  const r = await BRIDGE.call('save_config', {
    theme: (S.cfg || {}).theme, accent: (S.cfg || {}).accent,
    ui: { font_size: fsEl ? +fsEl.value : 13 },
    provider: providerPatch(),
  }).catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (r && r.ok) { S.cfg = r.config || S.cfg; applyTheme(); toast('Đã lưu cài đặt', 'ok'); }
  else toast((r && r.error) || 'không lưu được cài đặt', 'err');
});

/* ---------------- làm bài ---------------- */
async function pickAccount(contestKey) {
  const accs = (S.accounts || []).filter(a => a.contest === contestKey);
  if (!accs.length) return { err: 'empty' };
  if (accs.length === 1) return accs[0];
  // KHÔNG dùng window.prompt: nhiều bản WebView2 trả null vô điều kiện (kể cả
  // khi user chọn) → app im lặng, bấm "Làm bài" không có gì xảy ra.
  // Hỏi bằng modal trong trang.
  return await new Promise(resolve => {
    const wrap = $('#modal-pick');
    const list = $('#pick-list');
    if (!wrap || !list) return resolve({ err: 'empty' });
    list.innerHTML = '';
    let settled = false;
    const done = (val) => {
      if (settled) return;                       // chọn rồi lại Esc: chỉ tính 1 lần
      settled = true;
      S._pickDone = null;
      wrap.classList.add('hidden');
      document.removeEventListener('keydown', onKey);
      resolve(val);
    };
    function onKey(e) { if (e.key === 'Escape') done({ err: 'cancel' }); }
    // Esc / bấm nền (closeModals) chỉ ẩn modal → phải settle promise ở đây,
    // nếu không _openQueued treo và mọi lần "Làm bài" sau đều im lặng.
    S._pickDone = done;
    accs.forEach(a => {
      const b = document.createElement('button');
      b.className = 'btn';
      b.style.cssText = 'display:block;width:100%;text-align:left;margin-bottom:7px';
      const main = a.label || a.phone || a.email || a.cccd || '(chưa đặt tên)';
      const sub = [a.phone, a.email, a.cccd].filter(Boolean).join(' · ');
      b.innerHTML = `<b>${esc(main)}</b>` + (sub ? `<div class="mini">${esc(sub)}</div>` : '');
      b.onclick = () => done(a);
      list.appendChild(b);
    });
    on('#modal-pick-x', () => done({ err: 'cancel' }));
    on('#modal-pick-cancel', () => done({ err: 'cancel' }));
    wrap.classList.remove('hidden');
    document.addEventListener('keydown', onKey);
  });
}

let _openQueued = Promise.resolve();
function startExam(contestKey) {
  const p = _openQueued.then(() => _startExam(contestKey));
  _openQueued = p.catch(() => {});
  return p;
}

async function _startExam(contestKey) {
  let picked;
  try {
    picked = await pickAccount(contestKey);
  } catch (e) {
    toast('lỗi chọn tài khoản: ' + (e && e.message || e), 'err');
    return;
  }
  if (!picked || picked.err) {
    const e = picked && picked.err;
    if (e === 'cancel') return;                        // user tự huỷ, im lặng
    if (e === 'invalid') { toast('Số tài khoản không hợp lệ — bấm Làm bài lại', 'err'); return; }
    if (e === 'empty') { openAccModal(null, contestKey); toast('Chưa có tài khoản — điền vào form vừa mở', 'err'); return; }
    toast('Chưa có tài khoản cho cuộc thi này — thêm trước', 'err');
    return;
  }
  const acc = picked;
  const openingSeq = (S._openingSeq || 0) + 1;
  S._openingSeq = openingSeq;
  // Kiểm tài khoản đủ thông tin TRƯỚC khi mở đề — nếu thiếu (vd ATGT chưa có
  // CCCD) thì không mở đề, tránh đốt 1 lượt thi rồi mới phát hiện không nộp được.
  try {
    const chk = await BRIDGE.call('account_check', acc.id);
    if (openingSeq !== S._openingSeq) return;
    if (chk && chk.ok && chk.complete === false) {
      toast('Tài khoản còn thiếu: ' + (chk.missing_labels || chk.missing || []).join(', ')
            + ' — sửa ở tab Tài khoản rồi làm lại', 'err');
      return;
    }
  } catch (e) { /* không chặn: kiểm tra chỉ là tiền đề an toàn */ }
  // Báo trước khi mở đề: mở đề = tốn 1 lượt thi (BHTG 3 lượt/tuần).
  const c0 = contestByKey(contestKey);
  const luotTxt = c0 && c0.key === 'bhtg' ? 'BHTG chỉ có 3 lượt mỗi tuần.'
                : (c0 && c0.key === 'qdnd' ? 'QĐND có 2 lượt mỗi kỳ.' : '');
  if (!confirm(`Mở đề ${c0 ? c0.name : contestKey}?\n\n` +
               (luotTxt ? luotTxt + '\n\n' : '') +
               'Mở đề sẽ dùng 1 lượt thi.')) return;
  if (openingSeq !== S._openingSeq) return;
  S.attempt = null;
  S._openSeq = (S._openSeq || 0) + 1;
  const openSeq = S._openSeq;
  S.examSeq = (S.examSeq || 0) + 1;
  S.examStartedAt = null;
  S.acc = acc; S.answers = {}; S.essay = ''; S.essays = {}; S._examSubBase = null;
  // PHẢI reset cả nhãn nguồn + đề xuất của đề TRƯỚC. Không reset thì đề mới
  // (khoá câu trùng: QĐND dùng thutu, BHTG dùng index) sẽ mang nhãn 'html'
  // của đề cũ → nộp là học nhầm vào kho với nhãn "chắc chắn".
  S.sources = {}; S.suggested = {};
  go('exam');
  setText('#exam-title', contestByKey(contestKey).name);
  setText('#exam-sub', 'Đang mở đề…');
  setText('#exam-acc', acc.label || acc.phone || acc.email || '—');
  const eb = $('#exam-body');
  if (eb) eb.innerHTML = '<div class="empty"><span class="spin"></span> đang tải đề…</div>';

  let r;
  try {
    r = await BRIDGE.call('open_attempt', acc.id);
  } catch (e) {
    r = { ok: false, msg: 'mất kết nối bộ xử lý: ' + (e && e.message) };
  }
  if (openSeq !== S._openSeq) return;       // phiên mới đã mở: bỏ kết quả đề cũ
  if (!r || !r.ok) {
    if (r && r.need_verify) {
      S.attempt = null; setText('#exam-sub', '');
      await offerVerify(r, acc.id, async () => { await _startExam(contestKey); return false; });
      return;
    }
    // PHẢI xoá attempt cũ: nếu mở đề thất bại mà vẫn giữ S.attempt của đề
    // TRƯỚC thì nút "Nộp bài" vẫn bật và sẽ nộp lại đề cũ (POST vào đề đã
    // hết giờ) — mất lượt thi thật.
    S.attempt = null;
    if (eb) eb.innerHTML = `<div class="empty" style="color:var(--err)">${esc((r && r.msg) || 'không mở được đề')}</div>`;
    setText('#exam-sub', '');
    return;
  }
  S.examStartedAt = Date.now();
  S.attempt = r;
  setText('#exam-sub', r.deadlineAt ? ('Hạn nộp: ' + r.deadlineAt) : (r.slug ? ('Kỳ: ' + r.slug) : ''));
  // QĐND từ 30/11/2026 không còn nhúng đáp án đúng trong trang (chống gian lận).
  // Phải nói rõ: app không "biết trước" đáp án, chỉ dựa vào kho đã học + AI.
  const sub = $('#exam-sub');
  if (r.no_answer_key && sub) {
    sub.textContent += ' — trang không cung cấp đáp án đúng, '
      + 'app dùng kho đã học + AI nên có thể sai câu chưa từng gặp';
  }
  renderExam();
  // core/contests.py:310 — đề BHTG có thể thiếu câu (tải câu lỗi). backend VẪN
  // trả ok:True để hiện phần đã lấy được, nhưng `submit` sẽ TỪ CHỐI nộp (nộp
  // thiếu câu = mất điểm chắc chắn). Cảnh báo nằm trong renderExam() dưới dạng
  // băng đỏ THƯỜNG TRỰC (#exam-warn) — toast tự tắt thì người dùng quên mất.
  autoSolve(S.examSeq);   // tự điền trắc nghiệm; tự luận vẫn để người dùng chọn AI
}

/* ---------------- tự trả lời trắc nghiệm ---------------- */
function examQuestions() {
  const r = S.attempt || {};
  const mc = objs(r.questions);
  if (mc.length) {
    return mc.map(q => ({
      id: String(q.index != null ? q.index : q.thutu),
      text: q.content || q.text || '',
      options: objs(q.options).map((o, i) => ({ key: o.key || 'ABCD'[i], text: o.text || '' })),
      correctKey: q.correctKey || '',
    }));
  }
  const alt = objs(r.multipleChoice);
  if (alt.length) {
    return alt.map(q => ({
      id: String(q.id),
      text: q.title || '',
      options: objs(q.options).map((o, i) => ({ key: 'ABCD'[i], text: o.text || '' })),
      correctKey: '',
      media: !!q.media,
    }));
  }
  return [];
}

function autoBar(show, text, cancelable, seq) {
  const b = $('#auto-bar');
  if (!b) return;
  // Response cũ chỉ tắt bar chính nó bật; không cắt phiên mới.
  if (typeof seq === 'number' && (S.examSeq || 0) !== seq) return;
  b.classList.toggle('hidden', !show);
  const at = $('#auto-text');
  if (text && at) at.textContent = text;
  // Nút Huỷ: AI 20 câu có thể chạy tới ~90s, trước đây không có cách dừng
  let cx = $('#auto-cancel');

  if (show && cancelable !== false) {
    if (!cx) {
      cx = document.createElement('button');
      cx.id = 'auto-cancel';
      cx.className = 'btn';
      cx.style.cssText = 'margin-left:10px;padding:2px 10px;font-size:12px';
      cx.textContent = 'Huỷ';
      b.appendChild(cx);
    }
    cx.classList.remove('hidden');
    cx.onclick = () => { S.examSeq = (S.examSeq || 0) + 1; autoBar(false); toast('Đã huỷ tự trả lời', 'ok'); };
  } else if (cx) {
    cx.classList.add('hidden');
  }
}

async function autoSolve(seq) {
  const attempt = S.attempt;
  const qs = examQuestions();
  if (!qs.length) return;
  // seq: nếu người dùng đã chuyển sang đề khác trong lúc AI đang chạy, bỏ kết quả
  // — trước đây đáp án đề CŨ bị tô lên đề MỚI (câu trùng số thứ tự) => nộp sai.
  const mine = seq != null ? seq : S.examSeq;
  const c = contestByKey((S.acc || {}).contest);
  // Đo thật: đề 40 câu ~360s; cap auto_solve 600s (bridge.js). Ghi "~1 phút"
  // làm user tưởng app treo rồi tắt giữa lúc AI đang chạy.
  autoBar(true, `Đang tự trả lời ${qs.length} câu trắc nghiệm… (có thể tới 1–6 phút)`, true);
  const t0 = Date.now();
  // finally: nếu BRIDGE.call throw, thanh "Đang tự trả lời…" kẹt vĩnh viễn và
  // user không biết app đang làm gì. Phải luôn tắt/khôi phục.
  let r;
  try {
    r = await BRIDGE.call('auto_solve', (S.acc || {}).contest, qs, true);
  } catch (e) {
    if (S.attempt === attempt && mine === S.examSeq) {
      autoBar(false, undefined, false, mine);
      toast('lỗi tự trả lời: ' + (e && e.message || e), 'err');
    }
    return;
  }
  if (mine !== S.examSeq || S.attempt !== attempt) {
    if (S.attempt === attempt) autoBar(false, undefined, false, mine); // không cắt spinner của đề mới
    return;
  }
  if (!r || !r.ok) {
    autoBar(false, undefined, false, mine);
    toast('Không tự trả lời được: ' + aiErr((r && (r.error || r.msg)) || ''), 'err');
    return;
  }
  // LƯU NGUỒN đáp án: để khi nộp xong chỉ HỌC vào kho những câu có đáp án
  // chắc chắn (html/bank). Đáp án AI đoán có thể sai — học vào kho là đoán
  // mù, lần sau app tô sai và tin là "đã học".
  S.sources = (r && r.sources) || {};
  // `keys` = đáp án app ĐỀ XUẤT. Giữ lại để khi nộp chỉ học câu user nộp
  // ĐÚNG đề xuất; nếu user sửa tay thì không học (tránh học đáp án có thể sai).
  S.suggested = (r && r.keys) || {};
  // tô đáp án lên UI
  let n = 0;
  Object.entries(r.answers || {}).forEach(([qid, key]) => {
    const el = document.querySelector(`.q-opt[data-q="${CSS.escape(String(qid))}"][data-k="${CSS.escape(String(key))}"]`);
    if (!el) return;
    S.answers[qid] = key;
    $$(`.q-opt[data-q="${CSS.escape(qid)}"]`).forEach(x => x.classList.toggle('sel', x.dataset.k === key));
    n++;
  });
  const st = r.stats || {};
  const prog = $('#prog');
  if (prog) {
    const done = new Set($$('.q-opt.sel').map(x => x.dataset.q)).size;
    prog.textContent = `${done}/${qs.length} câu`;
    prog.className = 'pill' + (done === qs.length ? ' ok' : '');
  }
  autoBar(false, undefined, false, mine)
  // nhãn "cần xem hình" chỉ hiện ở câu AI không trả lời được
  const nm = new Set(arrs(r.needs_media).map(String));
  $$('[data-hint-q]').forEach(el => el.classList.toggle('hidden', !nm.has(String(el.dataset.hintQ))));
  $$('.q-card.need-media').forEach(el => el.classList.toggle('need-media', nm.has(String(el.dataset.q))));
  const src = [];
  if (st.html) src.push(`${st.html} có sẵn`);
  if (st.bank) src.push(`${st.bank} đã học`);
  if (st.ai) src.push(`${st.ai} nhờ AI`);
  const secs = ((Date.now() - t0) / 1000).toFixed(1);
  toast(`Tự trả lời ${n}/${qs.length} câu (${src.join(', ') || '—'}) · ${secs}s`, n === qs.length ? 'ok' : 'err');
  if (st.unsolved) {
    const nmedia = nm.size;
    // GIỮ chuỗi gốc rồi nối — `+=` làm chữ cộng dồn mỗi lần autoSolve chạy lại
    // (bấm "Tải lại đề" hoặc gọi 2 lần → "3 câu có hình… · 3 câu có hình…")
    const sub = $('#exam-sub');
    if (sub) {
      if (S._examSubBase == null) S._examSubBase = sub.textContent || '';
      sub.textContent = S._examSubBase + (nmedia
        ? ` · ${nmedia} câu có hình/video chưa tự trả lời được, cậu xem hình rồi chọn`
        : ` · còn ${st.unsolved} câu chưa có đáp án, cậu tự chọn`);
    }
  }
  if (c.has_essay) {
    // nhắc rõ: tự luận KHÔNG tự làm
    const hasEssay = !!document.querySelector('#essay, .essay-ta');
    if (hasEssay) toast('Phần tự luận chưa làm — chọn “Nhờ AI viết” hoặc tự viết', '');
  }
}

/* Mọi mảng do server trả: `[null]`, `["x"]`, `[{}]` đều làm `.map(q => q.content)`
   ném TypeError. Ném ở đây thì renderExam() chết giữa đường (màn thi trắng) và
   autoSolve() reject không ai bắt (unhandled, thanh AI không bao giờ hiện).
   ponytail: lọc phần tử không phải object; shape lạ bên trong object vẫn để
   `|| ''` / `|| []` của từng chỗ xử lý — không validate sâu hơn mức cần. */
const arrs = v => (Array.isArray(v) ? v : []);
const objs = v => arrs(v).filter(x => x && typeof x === 'object');

/* Đề tải THIẾU câu. Backend (core/contests.py) từ chối nộp, nhưng đường
   "resume" không có key `missing` — chỉ có `questionCount` — nên phải so số câu
   thực có với số câu đề khai. `questionCount` vắng/0 = KHÔNG BIẾT ⇒ không chặn
   (đừng làm đề cũ không nộp được).
   ponytail: một luật duy nhất cho cả băng đỏ lẫn nút Nộp; backend vẫn là chốt
   cuối — UI chỉ để người dùng biết TRƯỚC khi bấm. */
function paperShort(r) {
  r = r || {};
  if (Number(r.missing) > 0) return true;
  const want = Number(r.questionCount);
  if (!isFinite(want) || want <= 0) return false;
  const got = objs(r.questions).length;
  return got < want;
}

function renderExam() {
  const body = $('#exam-body');
  if (!body) return;                     // thiếu node ⇒ không kéo sập cả app
  const r = S.attempt || {}, c = contestByKey((S.acc || {}).contest);
  let html = '';

  // BHTG: options dạng key/text; QDND: thutu + options có key; ATGT: multipleChoice + essays
  let mcList = [];
  const rq = objs(r.questions);
  if (rq.length) {
    mcList = rq.map(q => ({
      id: String(q.index != null ? q.index : q.thutu),
      text: q.content || q.text || '',
      opts: objs(q.options).map((o, i) => ({ key: o.key || 'ABCD'[i], text: o.text || '' })),
      hint: '',
    }));
  } else if (objs(r.multipleChoice).length) {
    mcList = objs(r.multipleChoice).map(q => ({
      id: String(q.id), text: q.title,
      opts: objs(q.options).map((o, i) => ({ key: 'ABCD'[i], text: o.text })),
      media: !!q.media,
    }));
  }

  html += mcList.map((q, n) => `
    <div class="q-card${q.media ? ' need-media' : ''}" data-q="${esc(q.id)}">
      <div class="q-head">
        <div class="q-no">${n + 1}</div>
        <div class="q-text">${esc(q.text)}
          ${q.media ? '<div class="mini media-hint hidden" data-hint-q="' + esc(q.id) + '">📷 Câu này có hình/video — AI không xem được, cậu tự chọn</div>' : ''}
          ${q.hint ? `<div class="mini" style="color:var(--ok)">${esc(q.hint)}</div>` : ''}
        </div>
      </div>
      ${q.opts.map(o => `
        <div class="q-opt" data-q="${esc(q.id)}" data-k="${esc(o.key)}">
          <div class="q-key">${esc(o.key)}</div>
          <div class="q-opt-text">${esc(o.text)}</div>
        </div>`).join('')}
    </div>`).join('');

  // phần tự luận
  const essays = objs(r.essays).filter(e => e.title);
  const essQ = r.essayQuestion || '';
  if (c.key === 'atgt' && essays.length) {
    // ATGT: nhiều câu tự luận riêng, mỗi câu 1 ô
    html += `<div class="essay-box">
      <h3 style="margin:0 0 4px;font-size:13px">Phần tự luận — ${essays.length} câu</h3>
      <p class="mini" style="margin:0 0 12px;color:var(--fg2)">Mỗi câu trả lời riêng. Bấm “Nhờ AI viết” ở từng câu.</p>
      ${essays.map((e, i) => `
        <div class="essay-item" data-eid="${esc(e.id)}">
          <div class="essay-q"><b>Câu ${i + 1}.</b> ${esc(e.title)}</div>
          <textarea class="essay-ta" data-eid="${esc(e.id)}" placeholder="Trả lời câu ${i + 1}…"></textarea>
          <div class="essay-tools">
            <button class="btn" data-aiwrite="${esc(e.id)}">✍ Nhờ AI viết</button>
            <span class="counter" data-count="${esc(e.id)}">0 từ</span>
          </div>
        </div>`).join('')}
    </div>`;
  } else if (c.has_essay || essQ) {
    html += `<div class="essay-box">
      <h3 style="margin:0 0 8px;font-size:13px">Phần tự luận</h3>
      <p class="mini" style="margin:0 0 9px;color:var(--fg2);white-space:pre-wrap">${esc(essQ || 'Nhập nội dung tự luận.')}</p>
      <textarea id="essay" placeholder="Nội dung bài tự luận…"></textarea>
      <div class="essay-tools">
        <button class="btn" id="btn-ai-write">✍ Nhờ AI viết</button>
        <button class="btn" id="btn-ai-polish">✨ Nhờ AI sửa lại</button>
        <span class="counter" id="essay-count">0 từ</span>
      </div>
    </div>`;
  }

  if (!html) html = '<div class="empty">Đề không có câu hỏi nào trả về.</div>';
  body.innerHTML = `<div class="exam-bar">` + (paperShort(r) ? `
      <div class="exam-warn" id="exam-warn" style="color:var(--err);font:600 12px/1.5 system-ui;margin:0 0 10px">
        ⚠ mở được ${mcList.length}/${r.questionCount || '?'} câu — nộp bài sẽ bị chặn
        ${r.missingNote ? `<div style="font:400 11.5px/1.5 system-ui;opacity:.85;margin-top:3px">lý do: ${esc(r.missingNote)}</div>` : ''}
      </div>` : '') + `
      <span class="pill" id="prog">0/${mcList.length} câu</span>
      ${c.key === 'qdnd' && (r.lanthi) ? `<span class="pill">lượt ${esc(r.lanthi)}</span>` : ''}
      ${mcList.some(q => q.hint) ? '<span class="pill ok">đáp án có sẵn trong HTML</span>' : ''}
    </div>` + html;
  $$('.q-opt').forEach(el => {
    const chosen = S.answers[String(el.dataset.q)] === el.dataset.k;
    el.classList.toggle('sel', !!chosen);
  });
  const currentProg = $('#prog');
  if (currentProg) {
    const done = new Set($$('.q-opt.sel').map(x => x.dataset.q)).size;
    currentProg.textContent = `${done}/${mcList.length} câu`;
    currentProg.className = 'pill' + (done === mcList.length ? ' ok' : '');
  }
  $$('.q-opt').forEach(el => el.onclick = () => {
    const q = el.dataset.q, k = el.dataset.k;
    S.answers[q] = k;
    $$(`.q-opt[data-q="${CSS.escape(String(q))}"]`).forEach(x => x.classList.toggle('sel', x.dataset.k === k));
    const done = new Set($$('.q-opt.sel').map(x => x.dataset.q)).size;
    const p = $('#prog');
    if (p) { p.textContent = `${done}/${mcList.length} câu`; p.className = 'pill' + (done === mcList.length ? ' ok' : ''); }
  });

  const ta = $('#essay');
  if (ta) {
    ta.value = S.essay || '';
    const cnt = $('#essay-count');
    const upd = () => {
      S.essay = ta.value;
      if (cnt) cnt.textContent = ta.value.trim().split(/\s+/).filter(Boolean).length + ' từ';
    };
    ta.oninput = upd; upd();
    on('#btn-ai-write', () => aiEssay(essQ, false));
    on('#btn-ai-polish', () => aiEssay(essQ, true));
  }

  // Giữ nội dung tự luận khi view bị render lại; chỉ reset trong startExam.
  if (!S.essays || typeof S.essays !== 'object') S.essays = {};
  $$('.essay-ta').forEach(el => {
    const eid = el.dataset.eid;
    const rec = essays.find(e => String(e.id) === String(eid)) || {};
    el.value = S.essays[eid] || '';
    const cnt = $(`[data-count="${CSS.escape(String(eid))}"]`);
    const upd = () => {
      S.essays[eid] = el.value;
      if (cnt) cnt.textContent = el.value.trim().split(/\s+/).filter(Boolean).length + ' từ';
    };
    el.oninput = upd; upd();
    const btn = $(`[data-aiwrite="${CSS.escape(String(eid))}"]`);
    if (btn) btn.onclick = async () => {
      const old = btn.textContent;
      btn.disabled = true; btn.innerHTML = '<span class="spin"></span> đang viết…';
      let out;
      // finally: ai_write throw mà không có finally ⇒ nút kẹt "đang viết…"
      try { out = await aiWriteText(rec.title || '', 700); }
      catch (e) { toast('lỗi AI: ' + (e && e.message || e), 'err'); return; }
      finally { btn.disabled = false; btn.textContent = old; }
      if (!out) return;
      el.value = out;
      upd();
      toast('AI đã viết câu ' + (essays.indexOf(rec) + 1), 'ok');
    };
  });
}

async function aiWriteText(question, maxWords) {
  const system = 'Bạn là người Việt Nam viết bài dự thi pháp luật. Văn phong tự nhiên, cụ thể, ' +
    'không sáo rỗng, không dùng gạch đầu dòng quá nhiều. Chỉ trả về nội dung bài viết, ' +
    'không mở đầu bằng lời dẫn, không ghi tiêu đề.';
  const prompt = `Viết bài trả lời câu hỏi sau. YÊU CẦU: khoảng ${Math.round(maxWords * 0.7)}–${maxWords} từ, ` +
    `có dẫn căn cứ pháp lý cụ thể nếu có:\n\n${question}`;
  const r = await BRIDGE.call('ai_write', prompt, system)
    .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (!r || !r.ok) { toast(aiErr((r && (r.text || r.error)) || ''), 'err'); return ''; }
  let text = String(r.text || '').trim();
  const words = text.split(/\s+/).filter(Boolean);
  if (words.length > maxWords) {
    text = words.slice(0, maxWords).join(' ').replace(/[,;:\s]+$/, '') + '.';
  }
  return text;
}

async function aiEssay(question, polish) {
  const c = contestByKey(S.acc.contest);
  const maxWords = c.key === 'qdnd' ? 480 : 900;
  const system = 'Bạn là người Việt Nam viết bài dự thi pháp luật. Văn phong tự nhiên, cụ thể, ' +
    'không sáo rỗng, không dùng gạch đầu dòng quá nhiều. Chỉ trả về nội dung bài viết, ' +
    'không mở đầu bằng lời dẫn, không ghi tiêu đề.';
  let prompt;
  if (polish && S.essay.trim()) {
    prompt = `Sửa lại bài dưới đây cho rõ ràng, đúng chính tả, giữ nguyên ý. ` +
      `BẮT BUỘC không vượt quá ${maxWords} từ:\n\n${S.essay}`;
  } else {
    prompt = `Viết bài trả lời câu hỏi sau. YÊU CẦU BẮT BUỘC: độ dài trong khoảng ` +
      `${Math.round(maxWords * 0.8)}–${maxWords} từ, có dẫn căn cứ pháp lý cụ thể:\n\n${question}`;
  }
  const btns = [$('#btn-ai-write'), $('#btn-ai-polish')].filter(Boolean);
  if (!btns.length) return;                  // đề không có nút AI: đừng làm gì
  if (S._aiWriting) return;                  // bấm 2 lần = 2 lần gọi AI tốn tiền
  S._aiWriting = true;
  btns.forEach(b => { b.disabled = true; });
  const old = btns[0].textContent;
  btns[0].innerHTML = '<span class="spin"></span> đang viết…';
  let r;
  // finally: ai_write throw (backend chết) trước đây để nút kẹt "đang viết…"
  // và cờ chống bấm đôi không bao giờ được nhả.
  try {
    r = await BRIDGE.call('ai_write', prompt, system)
      .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  } finally {
    S._aiWriting = false;
    btns.forEach(b => { b.disabled = false; });
    btns[0].textContent = old;
  }
  if (!r || !r.ok) { toast(aiErr((r && (r.text || r.error)) || ''), 'err'); return; }

  let text = String(r.text || '').trim();
  // tự cắt nếu AI vượt giới hạn (QĐND 500 từ là điều kiện hợp lệ của bài)
  const words = text.split(/\s+/).filter(Boolean);
  if (words.length > maxWords) {
    text = words.slice(0, maxWords).join(' ').replace(/[,;:\s]+$/, '') + '.';
    toast(`AI viết ${words.length} từ — đã tự cắt về ${maxWords} từ`, 'err');
  }
  const ta = $('#essay');
  if (!ta) return;                     // đã rời màn thi khi chờ: bỏ kết quả
  ta.value = text; S.essay = text;
  if ($('#essay-count')) $('#essay-count').textContent = text.trim().split(/\s+/).filter(Boolean).length + ' từ';
  toast('AI đã viết xong', 'ok');
}

on('#btn-refresh', () => {
  if (S._reloading) return;                 // 2 click = 2 request mở đề = mất lượt
  // Tải lại đề = MỞ ĐỀ MỚI = dùng 1 LƯỢT THI (BHTG chỉ 3 lượt/tuần, QĐND 2/kỳ).
  // Trước đây chỉ hỏi về mất đáp án, không nói mất lượt → user bấm là mất thi.
  const hasWork = Object.keys(S.answers || {}).length > 0
    || String(S.essay || '').trim().length > 0
    || Object.keys(S.essays || {}).length > 0;
  let msg = 'Tải lại đề sẽ MỞ ĐỀ MỚI và DÙNG MỘT LƯỢT THI.';
  if (hasWork) msg += '\n\nCác đáp án và bài tự luận đang làm cũng sẽ bị XOÁ.';
  if (!confirm(msg + '\n\nTiếp tục?')) return;
  if (S.acc) {
    S._reloading = true;
    const rb = $('#btn-refresh');
    if (rb) rb.disabled = true;
    Promise.resolve(startExam(S.acc.contest)).finally(() => {
      S._reloading = false;
      if (rb) rb.disabled = false;
    });
  }
});
on('#btn-back', () => {
  // Hành động ĐẮT NHẤT mà app từng không hỏi: rời bài giữa lúc làm là mất
  // toàn bộ đáp án đã chọn (không lưu nháp). Phải confirm như các chỗ khác.
  const has = Object.keys(S.answers || {}).filter(k => S.answers[k]).length
              + (String(S.essay || '').trim() ? 1 : 0)
              + Object.values(S.essays || {}).filter(x => String(x || '').trim()).length;
  if (S.attempt && has && !confirm(
      'Rời khỏi bài thi?\n\nĐã làm ' + has + ' câu nhưng app KHÔNG lưu nháp — '
      + 'đáp án sẽ mất và phải làm lại từ đầu.')) return;
  // Về danh sách trong lúc mở đề = bỏ phiên chờ; response trễ không được dựng lại màn thi.
  S._openingSeq = (S._openingSeq || 0) + 1;
  S._openSeq = (S._openSeq || 0) + 1;
  S.examSeq = (S.examSeq || 0) + 1;  // kết quả AI cũng hết phiên
  go('contests');
});

on('#btn-submit', async () => {
  if (!S.acc || !S.attempt) return;
  // Đề tải thiếu câu (core/contests.py:310 trả ok:True + missing) — backend TỪ
  // CHỐI nộp. Chặn ngay ở đây bằng ĐÚNG câu của băng đỏ #exam-warn: để người
  // dùng bấm Nộp rồi mới thấy lỗi là tưởng đã nộp xong, đóng app đi.
  if (paperShort(S.attempt)) {
    toast(`mở được ${(S.attempt.questions || []).length}/${S.attempt.questionCount || '?'} câu`
          + ' — nộp bài sẽ bị chặn. Quay lại rồi mở lại đề.', 'err');
    return;
  }
  const c = contestByKey(S.acc.contest);
  let answers = {};
  if (c.key === 'atgt') {
    const map = {};
    $$('.q-opt.sel').forEach(el => {
      const qid = el.dataset.q;
      const qq = (S.attempt.multipleChoice || []).find(x => String(x.id) === qid);
      if (!qq) return;
      const idx = 'ABCD'.indexOf(el.dataset.k);
      const opt = (qq.options || [])[idx];
      // KEY phải là `id` — client thật của ATGT gửi `{qid: {id, text}}`.
      // Trước đây gửi `{optionId, text}`: server đọc `.id` ra undefined ⇒
      // ĐÁP ÁN BỊ BỎ QUA ÂM THẦM dù RSC trả về "error":null (nộp thành công
      // nhưng 0 câu được ghi nhận). Giữ `optionId` để không phá chỗ khác.
      if (opt) map[qid] = { id: opt.id, optionId: opt.id, text: opt.text || '' };
    });
    answers = { answers: map, essays: Object.assign({}, S.essays || {}),
                examTime: Math.max(0, Math.floor((Date.now() - (S.examStartedAt || Date.now())) / 1000)) };
    // BẪY: nếu đề không có danh sách câu tự luận (essays rỗng) thì UI vẽ 1 ô
    // textarea #essay duy nhất → giá trị nằm ở S.essay, KHÔNG ở S.essays.
    // Không gộp vào đây thì bài đã viết bị bỏ im lặng mà vẫn báo "nộp thành công".
    if (String(S.essay || '').trim()) answers.essays.essay = S.essay;
  } else if (c.key === 'qdnd') {
    // KHÔNG fallback về q.correctKey: đó là đáp án ĐÚNG, tự điền cho câu user
    // chưa chọn là gian lận ngầm (backend đã cố ý bỏ — contests.py).
    // Câu chưa chọn → gửi rỗng để trang ghi nhận "không trả lời".
    objs(S.attempt.questions).forEach(q => {
      answers[String(q.thutu)] = S.answers[String(q.thutu)] || '';
    });
    answers.essay = S.essay;
  } else {
    answers = S.answers;
  }
  let miss = false;
  if (c.key === 'atgt') {
    // answers = {answers: map, essays: {...}} → phải kiểm tra SỐ câu trả lời,
    // không kiểm tra số key của wrapper (luôn = 2 → cảnh báo không bao giờ hiện)
    const nMap = Object.keys(answers.answers || {}).length;
    const nEss = Object.keys(answers.essays || {}).length;
    miss = nMap === 0;
    if (miss) { toast('Chưa trả lời câu nào', 'err'); return; }
  } else {
    miss = Object.keys(answers).length === 0;
  }
  if (miss) { toast('Chưa trả lời câu nào', 'err'); return; }
  // Đếm câu TRỐNG và nói rõ trong hộp xác nhận — trước đây chỉ hỏi "Nộp bài?"
  // nên người dùng không biết còn bao nhiêu câu chưa làm.
  let total = 0, done = 0;
  const selQ = new Set($$('.q-opt.sel').map(el => el.dataset.q));
  if (c.key === 'atgt') {
    total = objs(S.attempt.multipleChoice).length;
    done = selQ.size;
  } else {
    total = objs(S.attempt.questions).length;
    // đếm câu ĐÃ CHỌN (S.answers) chứ không phải số key có giá trị — trước đây
    // fallback correctKey làm mọi câu "có giá trị" ⇒ báo "đã trả lời đủ 10/10"
    done = Object.keys(S.answers || {}).filter(k => S.answers[k]).length;
  }
  const missing = Math.max(0, total - done);
  const warn = missing
    ? `

CÒN ${missing}/${total} CÂU CHƯA TRẢ LỜI — nộp luôn sẽ tính là sai.`
    : `

Đã trả lời đủ ${total}/${total} câu.`;
  if (!confirm('Nộp bài?' + warn)) return;
  const attempt = S.attempt, acc = S.acc, examSeq = S.examSeq;
  const b = $('#btn-submit'); if (!b) return;
  // Chặn nộp 2 lần: nút bị disable chỉ chặn click trên CHÍNH nút đó — user
  // vẫn có thể quay lại màn thi rồi nộp lại trong lúc request đầu còn bay.
  if (S._submitting === attempt) return;
  S._submitting = attempt;
  b.disabled = true; b.textContent = 'đang nộp…';
  let r;
  try {
    r = await BRIDGE.call('submit', acc.id, attempt, answers, S.sources || {},
                          S.suggested || {});
  } catch (e) {
    r = { ok: false, msg: 'mất kết nối bộ xử lý: ' + (e && e.message) };
  } finally {
    // luôn bật lại nút, kể cả khi API ném → trước đây nút kẹt 'đang nộp…' vĩnh viễn
    b.disabled = false; b.textContent = 'Nộp bài';
    S._submitting = null;
  }
  // BHTG trả {ok:false, partial:true} = bài CÓ THỂ đã lên server (không đọc
  // được phản hồi). Hiện nguyên văn lời backend, KHÔNG kèm "thử lại": nộp lại
  // có thể đốt thêm lượt. Ở lại màn thi để người dùng tự kiểm tra trang thi.
  if (r && r.partial) {
    S.attempt = S.attempt || attempt;
    S._partial = true;
    toast(r.error || r.msg || 'Không rõ bài đã nộp được chưa — MỞ TRANG THI kiểm tra', 'err');
    return;
  }
  toast((r && r.msg) || ((r && r.ok) ? 'đã nộp' : 'lỗi nộp'), (r && r.ok) ? 'ok' : 'err');
  // Kho đáp án: báo số câu ĐÃ HỌC để lần sau khỏi hỏi AI. Trước đây con số này
  // có trong response nhưng UI không hiện ⇒ học 0 câu (lỗi) cũng im lặng.
  if (r && r.ok) {
    if (r.learn_error) toast('lỗi học kho đáp án: ' + r.learn_error, 'err');
    else if (r.learned != null) {
      if (r.learned) toast(`· kho đáp án +${r.learned} câu`, 'ok');
      else if (r.learn_skipped)
        toast('· không học được câu nào (đáp án không chắc chắn)', '');
    }
  }
  if (r && r.ok && S.attempt === attempt && S.acc === acc && S.examSeq === examSeq)
    go('contests');
});

/* ================= proxy pool ================= */
async function loadProxies() {
  let r;
  try {
    r = await BRIDGE.call('proxies');
  } catch (e) {
    // KHÔNG đặt `items: []` ở đây: mảng rỗng = "kho trống thật" ⇒ UI xoá sạch
    // danh sách đang có. Không có `items` ⇒ coi như lỗi ⇒ GIỮ kho cũ.
    r = { ok: false, error: 'mất kết nối: ' + (e && e.message) };
  }
  // Backend chết/lỗi: GIỮ kho proxy cũ, đừng xoá sạch thành "Kho đang trống"
  // (người dùng tưởng mất hết proxy — giống loadAccounts ở app.js:300).
  if (Array.isArray(r && r.items)) {
    S.proxies = arrs(r.items).filter(p => p && p.id);
    S.pxStats = r || {};
  }
  renderProxies();
  const nav = $('#px-nav-count');
  if (nav) nav.textContent = String(S.proxies.length);
  return S.proxies;
}

function renderProxies() {
  const box = $('#px-list');
  if (!box) return;
  S.proxies = arrs(S.proxies).filter(p => p && typeof p === 'object' && p.id);
  const st = S.pxStats || {};
  if ($('#px-count')) $('#px-count').textContent = String(st.count || 0);
  if ($('#px-sum')) $('#px-sum').innerHTML = [
    `<span class="pill ok">${st.alive || 0} sống</span>`,
    `<span class="pill err">${st.dead || 0} chết</span>`,
    `<span class="pill">${st.untested || 0} chưa test</span>`,
  ].join('');

  if (!S.proxies.length) {
    box.innerHTML = '<div class="empty">Kho đang trống. Bấm “+ Thêm proxy” để dán danh sách.</div>';
    return;
  }
  box.innerHTML = S.proxies.map(p => {
    const cls = p.alive === true ? 'ok' : p.alive === false ? 'err' : 'wait';
    const who = (p.usedBy || []).length;
    return `<div class="px-row${p.alive === false ? ' is-dead' : ''}">
      <span class="px-dot ${cls}" title="${p.alive === true ? 'sống' : p.alive === false ? 'chết' : 'chưa test'}"></span>
      <span class="px-url">${esc(p.masked)}</span>
      <span class="px-meta">${p.ip ? esc(p.ip) + ' · ' : ''}${who} tk</span>
      <span class="px-actions">
        <button class="btn" data-px-test="${esc(p.id)}">Test</button>
        <button class="btn danger" data-px-del="${esc(p.id)}">Xoá</button>
      </span>
    </div>${p.error ? `<p class="px-err">${esc(p.error)}</p>` : ''}`;
  }).join('');

  $$('[data-px-test]').forEach(b => b.onclick = async () => {
    b.disabled = true; b.textContent = '…';
    let r;
    // finally: BRIDGE.call throw ⇒ nút kẹt "…" và không ai biết vì sao
    try { r = await BRIDGE.call('test_proxies', [b.dataset.pxTest]).catch(e => {
      toast('lỗi test: ' + (e && e.message || e), 'err'); return null;
    }); }
    finally { b.disabled = false; b.textContent = 'Test'; }
    if (!r) return;
    await loadProxies();
    const it = (r.items || []).find(i => i.id === b.dataset.pxTest);
    toast(it ? (it.alive ? 'Proxy sống — IP ' + it.ip : 'Proxy chết: ' + (it.error || '').slice(0, 60))
             : 'không test được', it && it.alive ? 'ok' : 'err');
  });
  $$('[data-px-del]').forEach(b => b.onclick = async () => {
    if (!confirm('Xoá proxy này khỏi kho? (tài khoản đang dùng vẫn giữ nguyên chuỗi proxy)')) return;
    const r = await BRIDGE.call('remove_proxy', b.dataset.pxDel)
      .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
    if (!r || !r.ok) { toast((r && r.error) || 'không xoá được', 'err'); return; }
    await loadProxies();
  });
}

on('#btn-px-add-toggle', () => {
  const box = $('#px-add-box');
  if (!box) return;
  const show = box.style.display === 'none';
  box.style.display = show ? '' : 'none';
  if (show && $('#px-input')) $('#px-input').focus();
});
on('#btn-px-cancel', () => { const b = $('#px-add-box'); if (b) b.style.display = 'none'; });

on('#btn-px-add', async () => {
  const text = ($('#px-input') || {}).value ? $('#px-input').value.trim() : '';
  if (!text) { toast('Chưa dán gì', 'err'); return; }
  const r = await BRIDGE.call('add_proxies', text)
    .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (!r || !r.ok) { toast((r && r.error) || 'không thêm được proxy', 'err'); return; }
  const el = $('#px-add-result');
  if (el) el.innerHTML = `Đã thêm <b>${r.added || 0}</b> proxy` +
    (r.skipped ? ` · bỏ qua ${r.skipped} (đã có)` : '') +
    (r.bad && r.bad.length ? `<br><span style="color:var(--err)">Không nhận ra ${r.bad.length} dòng: ${esc(r.bad.slice(0, 3).join(' | '))}</span>` : '');
  if ($('#px-input')) $('#px-input').value = r.bad && r.bad.length ? r.bad.join('\n') : '';
  await loadProxies();
  toast('Đã thêm ' + (r.added || 0) + ' proxy', r.added ? 'ok' : 'err');
});

on('#btn-px-test', async ev => {
  const btn = ev.currentTarget;
  if (!S.proxies.length) { toast('Kho trống', 'err'); return; }
  if (btn.dataset.busy) return;              // bấm 2 lần = 2 vòng test (chậm, tốn)
  btn.dataset.busy = '1';
  btn.disabled = true;
  const old = btn.textContent;
  btn.innerHTML = '<span class="spin"></span> đang test…';
  // hiện trạng thái "đang test" cho mọi dòng
  $$('.px-dot').forEach(d => { d.className = 'px-dot wait'; });
  const r = await (async () => {
    try { return await BRIDGE.call('test_proxies', null); }
    catch (e) { toast('Lỗi kiểm tra proxy: ' + (e && e.message || e), 'err'); return null; }
    finally { delete btn.dataset.busy; btn.disabled = false; btn.textContent = old; }
  })();
  if (!r) return;
  await loadProxies();
  toast(`Test xong: ${r.alive || 0}/${r.tested || 0} sống`, (r.alive || 0) > 0 ? 'ok' : 'err');
});

on('#btn-px-assign-all', async ev => {
  const btn = ev.currentTarget;
  const ids = S.accounts.map(a => a.id);
  if (!ids.length) { toast('Chưa có tài khoản nào', 'err'); return; }
  if (btn.dataset.busy) return;
  btn.dataset.busy = '1';
  btn.disabled = true;
  let r;
  // finally: reject trước đây để nút disabled vĩnh viễn
  try {
    r = await BRIDGE.call('assign_proxies_bulk', ids, true)
      .catch(e => ({ ok: false, errors: [{ error: (e && e.message) || String(e) }] }));
  } finally {
    delete btn.dataset.busy; btn.disabled = false;
  }
  await loadProxies();
  await loadAccounts(); renderAccounts();
  if (!r || !r.ok) { toast(((r && r.errors && r.errors[0]) || {}).error || 'không cấp được', 'err'); return; }
  toast(`Đã cấp proxy cho ${r.count} tài khoản`, 'ok');
});

/* ================= nút Làm mới (dò kỳ + hạn mới) ================= */
async function refreshContests() {
  // Chống bấm lặp: mỗi lượt = 4 adapter + POST login từng tài khoản ⇒ dồn dập
  // là 429 (BHTG throttle ~9 login/vài giây). `disabled` KHÔNG đủ: loadStatus()
  // chạy nền từ boot có `finally` bật lại chính nút này giữa lúc refresh.
  if (S._refreshing) return;
  S._refreshing = true;
  const btn = $('#btn-refresh-contests');
  if (btn) { btn.disabled = true; btn.classList.add('busy'); }
  const age = $('#status-age');
  if (age) age.textContent = 'đang dò kỳ mới…';
  let r = null;
  // try/finally: trước đây promise reject (file data bị khoá, mạng đứt) là nút
  // disabled + busy VĨNH VIỄN, người dùng phải tắt app.
  try {
    r = await BRIDGE.call('refresh_contests', true);
  } catch (e) {
    r = { ok: false, msg: (e && e.message) || 'lỗi kết nối' };
  } finally {
    S._refreshing = false;
    if (btn) { btn.disabled = false; btn.classList.remove('busy'); }
  }

  if (!r || !r.ok) {
    if (age) age.textContent = '';
    toast('Không làm mới được: ' + aiErr((r && (r.msg || r.error)) || ''), 'err');
    return;
  }

  // CHỈ ghi đè khi backend thật sự dò được gì đó. Mất mạng → statuses:{} thì
  // giữ hạn cũ: trước đây mọi card thành "Chưa rõ hạn" và nút "Làm bài" BẬT LẠI
  // cho cuộc thi đã hết hạn (state!=='expired') → người dùng mở đề đã đóng.
  if (r.statuses && Object.keys(r.statuses).length) {
    // EPOCH CHUNG với loadStatus (:224/:238): refresh ghi hạn MỚI ⇒ vô hiệu
    // mọi loadStatus đang bay, không cho nó ghi đè hạn cũ ⇒ nút "Làm bài"
    // không bật lại cho cuộc thi đã đóng. (Bump TRONG khối này: refresh fail
    // thì không bump, loadStatus đang bay vẫn được ghi hạn hợp lệ.)
    S._statusSeq = (S._statusSeq || 0) + 1;
    S.status = r.statuses;
  }
  // bỏ cache form để select kỳ lấy danh sách mới (backend cũng đẩy cache
  // kỳ mới sau "Làm mới" — xem app_web.refresh_contests)
  S._forms = {};
  if (r.order && Array.isArray(r.order) && Array.isArray(S.contests) && r.order.length === S.contests.length) {
    S.contests.sort((a, b) => r.order.indexOf(a.key) - r.order.indexOf(b.key));
  }
  if (age && r.checkedAt) {
    age.textContent = 'cập nhật ' + new Date(r.checkedAt * 1000)
      .toLocaleTimeString('vi-VN', { hour: '2-digit', minute: '2-digit' });
  }
  await loadAccounts();
  renderContests(); renderAccounts();

  // báo cáo: kỳ nào mới, tự điền cho bao nhiêu tài khoản
  const parts = [];
  Object.entries(r.details || {}).forEach(([k, d]) => { if (d) parts.push(`${k}: ${d}`); });
  const filled = Object.values(r.filled || {}).reduce((a, b) => a + b, 0);
  let msg = parts.join(' · ');
  if (filled) msg += ` — tự điền kỳ mới cho ${filled} tài khoản`;
  const okN = Object.values(r.statuses || {}).filter(x => x && x.ok).length;
  // đừng báo xanh khi thật ra chẳng dò được cuộc thi nào
  toast(msg || (okN ? `Đã làm mới ${okN} cuộc thi`
                     : 'Không dò được cuộc thi nào — kiểm tra mạng/proxy'),
        (parts.length || okN) ? 'ok' : 'err');
}

/* ================= thêm / xoá cuộc thi tự thêm ================= */
async function addFromScan(url, name, notes, btn) {
  if (!url) { toast('Không có địa chỉ trang', 'err'); return; }
  if (btn && btn.dataset.busy) return;      // chống bấm 2 lần nhanh
  const label = btn ? btn.textContent : '';
  if (btn) { btn.dataset.busy = '1'; btn.disabled = true; btn.innerHTML = '<span class="spin"></span>'; }
  let r;
  try {
    r = await BRIDGE.call('add_contest_from_scan', name || '', url, notes || '', '');
  } catch (e) {
    r = { ok: false, error: 'không gọi được server: ' + (e && e.message) };
  }
  if (btn) { btn.disabled = false; btn.textContent = label; delete btn.dataset.busy; }
  if (!r || !r.ok) { toast((r && r.error) || 'không thêm được', 'err'); return; }

  if (Array.isArray(r.contests)) S.contests = r.contests.filter(c => c && c.key);
  S._forms = {};
  await loadStatus(true);
  renderContests();
  if (btn) { btn.textContent = '✓ Đã thêm'; btn.classList.add('ok'); btn.disabled = true; }
  toast('Đã thêm vào danh sách chính — đang dò hạn…', 'ok');
}

async function removeContest(key, name) {
  const nAcc = (S.accounts || []).filter(a => a.contest === key).length;
  const extra = nAcc ? `\n\n⚠ SẼ XOÁ LUÔN ${nAcc} tài khoản (kèm mật khẩu) của cuộc thi này.` : '';
  if (!confirm('Xoá "' + (name || key) + '" khỏi danh sách?' + extra +
               '\n(không xoá được 3 cuộc thi có bộ xử lý sẵn)')) return;
  const r = await BRIDGE.call('remove_contest', key)
    .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (!r || !r.ok) { toast((r && r.error) || 'không xoá được', 'err'); return; }
  if (Array.isArray(r.contests)) S.contests = r.contests.filter(c => c && c.key);
  S._forms = {};
  await loadAccounts();          // backend xoá luôn tài khoản của cuộc thi bị xoá
  renderAccounts();
  await loadStatus(true);
  renderContests();
  toast('Đã xoá', 'ok');
}

/* ================= khôi phục contests.json từ .bak ================= */
async function restoreContestsBackup() {
  if (!confirm('Khôi phục data/contests.json từ bản .bak?\n'
               + 'Danh sách hiện tại sẽ bị thay bằng bản trong .bak.')) return;
  const r = await BRIDGE.call('restore_contests_backup')
    .catch(e => ({ ok: false, error: (e && e.message) || String(e) }));
  if (!r || !r.ok) { toast((r && r.error) || 'không khôi phục được', 'err'); return; }
  if (Array.isArray(r.contests)) S.contests = r.contests.filter(c => c && c.key);
  S._forms = {};
  await loadStatus(true);
  renderContests();
  toast('Đã khôi phục ' + (r.count || 0) + ' cuộc thi từ .bak', 'ok');
}

/* ================= quét cuộc thi mới ================= */
async function runScan(force) {
  const btn = $('#btn-scan'), bar = $('#scan-bar'), body = $('#scan-body');
  if (!btn || !bar || !body) return;
  if (S._scanning) return;                   // 2 click = 2 lần quét (chậm, tốn)
  S._scanning = true;
  const useAi = $('#scan-use-ai') ? $('#scan-use-ai').checked : true;
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> đang quét…';
  bar.classList.remove('hidden');
  if ($('#scan-text')) $('#scan-text').textContent = 'Đang tìm trên web' + (useAi ? ' và nhờ AI phán…' : '…');
  body.innerHTML = '<div class="empty">Đang quét, chờ chút…</div>';
  const t0 = Date.now();
  let r;
  try {
    r = await BRIDGE.call('scan_contests', useAi, !!force);   // force=undefined: dùng cache 15 phút
  } catch (e) {
    r = { ok: false, error: (e && e.message) || 'không gọi được server' };
  } finally {
    S._scanning = false;
    btn.disabled = false;
    btn.innerHTML = '◎ Quét ngay';
    bar.classList.add('hidden');
  }
  renderScan(r || {}, Math.round((Date.now() - t0) / 1000));
}

function renderScan(r, secs) {
  const box = $('#scan-body');
  if (!box) return;
  const age = $('#scan-age');
  if (age) {
    age.textContent = r.cached
      ? 'kết quả cũ ' + Math.round((r.age || 0) / 60) + ' phút'
      : (secs != null ? 'quét ' + secs + 's' : '');
  }
  if (!r.ok) {
    const firstErr = arrs(r.errors).map(String)[0] || r.error || 'không rõ';
    box.innerHTML = '<div class="empty" style="color:var(--err)">Quét lỗi: '
      + esc(firstErr) + '</div>';
    return;
  }

  const cands = arrs(r.candidates).filter(c => c && typeof c === 'object');
  const good = cands.filter(c => c.verdict === 'tot');
  const maybe = cands.filter(c => c.verdict === 'co_the');
  const no = cands.filter(c => c.verdict === 'khong');

  // Vì sao "không có gì nghi vấn": đếm từng bước của pipeline quét.
  const st = (r.stages && typeof r.stages === 'object') ? r.stages : {};
  const stLine = [
    ['tìm được', st.searched], ['còn lại', st.fresh], ['sau lọc tiêu đề', st.titled],
    ['tải được', st.fetched], ['điểm đủ', st.scored],
  ].filter(x => typeof x[1] === 'number')
   .map(x => `${x[0]} ${x[1]}`).join(' → ');

  let html = '<div class="scan-sum">'
    + `<span class="pill ok">${good.length} nên thêm</span>`
    + `<span class="pill warn">${maybe.length} có thể</span>`
    + `<span class="pill">${no.length} loại</span>`
    + `<span class="pill">${r.total || 0} trang đã xét</span>`
    + ((arrs(r.skipped).length) ? `<span class="pill">bỏ qua ${arrs(r.skipped).length} (đã có)</span>` : '')
    + '</div>';

  if (stLine) {
    html += `<div class="mini" style="margin:2px 0 8px;opacity:.8">${esc(stLine)}</div>`;
  }

  if (!cands.length) {
    html += '<div class="empty">Không tìm thấy trang nào. '
      + 'Có thể mạng bị chặn hoặc máy tìm kiếm tạm từ chối — thử lại sau ít phút.</div>';
  }

  const card = (c) => {
    const v = c.verdict || 'khong';
    const vlabel = { tot: 'NÊN THÊM', co_the: 'CÓ THỂ', khong: 'LOẠI' }[v] || v;
    // so trùng theo scheme+host+path+QUERY — giống _norm_url() của backend.
    // Giữ query vì cổng thường phân biệt cuộc thi bằng query (?k=1 vs ?k=2)
    const norm = (u) => {
      try {
        const p = new URL(u);
        return (p.protocol + '//' + p.host + p.pathname + p.search).replace(/\/+$/, '').toLowerCase();
      } catch { return String(u || '').replace(/\/+$/, '').toLowerCase(); }
    };
    const daCo = (S.contests || []).some(x => x && norm(x.origin) === norm(c.url) && norm(c.url) !== '');
    return `<div class="scan-item v-${esc(v)}">
      <div class="scan-main">
        <div class="scan-title">${esc(c.title || c.host)}</div>
        <div class="scan-host">${esc(c.host)}${c.deadline_text ? ' · hạn ' + esc(c.deadline_text) : ''}</div>
        <div class="scan-why">${esc(c.ly_do || '')} <span style="opacity:.6">(${c.by === 'ai' ? 'AI chấm' : 'máy tự lọc'} · ${esc(String(c.score || 0))} điểm)</span></div>
        ${c.snippet ? `<div class="scan-snip">${esc(c.snippet)}</div>` : ''}
        <div class="scan-actions">
          ${daCo
            ? '<span class="pill ok" style="align-self:center">✓ đã có trong danh sách</span>'
            : `<button class="btn primary" data-scan-add="${esc(c.url)}" data-name="${esc((c.title || c.host || '').slice(0, 130))}">+ Thêm vào danh sách</button>`}
          <button class="btn" data-scan-open="${esc(c.url)}">Mở trang</button>
          <button class="btn" data-scan-copy="${esc(c.url)}">Copy link</button>
        </div>
      </div>
      <div class="scan-side"><span class="vbadge ${esc(v)}">${esc(vlabel)}</span></div>
    </div>`;
  };

  if (good.length) html += '<h3 style="margin:14px 0 8px;font-size:12.5px;color:var(--ok)">Nên thêm vào app</h3>' + good.map(card).join('');
  if (maybe.length) html += '<h3 style="margin:14px 0 8px;font-size:12.5px;color:var(--warn)">Có thể phù hợp — cậu tự xem</h3>' + maybe.map(card).join('');
  if (no.length) html += '<h3 style="margin:14px 0 8px;font-size:12.5px">Loại</h3>' + no.map(card).join('');

  const errs = arrs(r.errors);
  if (errs.length) {
    html += `<p class="mini" style="margin-top:12px;color:var(--fg3)">Ghi chú: ${esc(errs.map(String).join(' · '))}</p>`;
  }
  box.innerHTML = html;

  $$('[data-scan-open]').forEach(b => b.onclick = () =>
    BRIDGE.call('open_external', b.dataset.scanOpen)
      .catch(e => toast('không mở được trang: ' + (e && e.message || e), 'err')));
  $$('[data-scan-add]').forEach(b => b.onclick = () =>
    addFromScan(b.dataset.scanAdd, b.dataset.name, 'Thêm từ kết quả quét', b)
      .catch(e => toast('không thêm được: ' + (e && e.message || e), 'err')));
  $$('[data-scan-copy]').forEach(b => b.onclick = async () => {
    try { await navigator.clipboard.writeText(b.dataset.scanCopy); toast('Đã copy link', 'ok'); }
    catch { toast('Không copy được', 'err'); }
  });
}

on('#btn-scan', () => runScan(false));

/* ---------------- boot ---------------- */
/* `on()` bỏ qua id thiếu một cách im lặng ⇒ một id bị đổi tên thành nút chết
   vĩnh viễn, không ai thấy. Chỉ kiểm tra CỬA VÀO (không kiểm 74 id: đổi tên
   một nhãn trang trí không được phép làm hỏng app). `data-exam` / `data-login`
   là nút dựng động sau khi có dữ liệu ⇒ kiểm khung chứa của chúng. */
const DOORWAYS = ['#btn-submit', '#btn-scan', '#btn-refresh-contests',
                  '#btn-add-acc', '#modal-acc-save', '#contest-grid', '#account-list'];
function checkDoorways() {
  const miss = DOORWAYS.filter(s => !$(s));
  if (!miss.length) return true;
  const msg = 'Thiếu thành phần giao diện: ' + miss.join(', ');
  console.error('[ui] ' + msg);
  toast(msg, 'err');
  return false;
}
(async function boot() {
  // GẮN ĐIỀU HƯỚNG NGAY khi parse — nếu API chưa sẵn sàng thì menu vẫn bấm
  // được (trước đây gắn SAU BRIDGE.wait() nên app mở ra mà mọi nút câm).
  $$('.nav-item').forEach(b => b.onclick = () => go(b.dataset.view));
  checkDoorways();            // id đổi tên ⇒ báo to, không im lặng
  on('#btn-refresh-contests', refreshContests);
  on('#btn-restore-contests', restoreContestsBackup);
  const rg = $('#contest-grid');
  if (rg) rg.innerHTML = '<div class="empty"><span class="spin"></span> đang tải danh sách…</div>';

  const a = await BRIDGE.wait();
  if (!a) {
    const miss = (window.BRIDGE && BRIDGE.missing) || [];
    setStatus(miss.length ? ('Thiếu API: ' + miss.slice(0, 4).join(', ')) : 'Không kết nối được API', false);
    if (rg) rg.innerHTML = '<div class="empty" style="color:var(--err)">'
      + 'Không kết nối được bộ xử lý của app.<br>'
      + (miss.length ? 'Thiếu: ' + esc(miss.join(', ')) : 'Bộ xử lý Python chưa sẵn sàng.')
      + '<br><br><button class="btn primary" onclick="location.reload()">Thử lại</button></div>';
    return;
  }
  setStatus(BRIDGE.ok ? 'Đã kết nối' : 'CHẾ ĐỘ XEM TRƯỚC — dữ liệu là giả', BRIDGE.ok);
  if (!BRIDGE.ok) {
    // Băng rôn toàn màn hình: trước đây chỉ có dòng chữ 11px ở góc, người dùng
    // tưởng app đã có sẵn tài khoản của ai đó / tưởng dữ liệu là thật.
    const bar = document.createElement('div');
    bar.id = 'stub-bar';
    bar.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:9999;background:#B3261E;' +
      'color:#fff;font:600 13px/1.5 system-ui,sans-serif;padding:8px 14px;text-align:center';
    bar.textContent = 'CHẾ ĐỘ XEM TRƯỚC — đây KHÔNG phải ứng dụng thật. Dữ liệu hiển thị là MẪU (giả), ' +
      'không lưu gì và không đăng nhập được. Hãy chạy ContestHub.exe.';
    document.body.appendChild(bar);
    document.body.style.paddingTop = '38px';
  }

  // BOOT phải bọc try: nếu MỘT lời gọi API throw (bridge chưa sẵn sàng, backend
  // lỗi) thì trước đây cả app đứng ở "đang tải danh sách…" vĩnh viễn, không nút
  // thử lại. Giờ bắt lỗi, hiện thông báo RÕ + cho bấm thử lại.
  try {
    const cr = await BRIDGE.call('get_config');
    S.cfg = (cr && cr.config) || {};
    applyTheme();

    const cc = await BRIDGE.call('contests');
    // server trả null / dict sai hình dạng ⇒ card + sort sẽ ném TypeError
    S.contests = (cc && Array.isArray(cc.contests)) ? cc.contests.filter(c => c && c.key) : [];
    S._contestsLoaded = !!(cc && cc.ok);
    await loadAccounts();

    await loadProxies();        // nạp kho proxy để modal + badge sẵn sàng

    go('contests');
    loadStatus(false);          // nền: hạn thật từ server
    window.__booted = true;
  } catch (e) {
    window.__bootErr = String((e && e.message) || e);
    const grid = $('#contest-grid');
    if (grid) grid.innerHTML = '<div class="empty" style="color:var(--err)">'
      + esc('Không khởi động được: ' + window.__bootErr)
      + '<br><br><button class="btn primary" onclick="location.reload()">'
      + 'Thử lại</button></div>';
    // `#app-state` KHÔNG tồn tại trong index.html ⇒ nhánh này chết, trạng thái
    // lỗi không bao giờ hiện. Dùng đúng phần tử có sẵn: status-text + dot.
    setStatus('lỗi khởi động', false);
    toast('Không khởi động được app: ' + window.__bootErr, 'err');
  }
})();
