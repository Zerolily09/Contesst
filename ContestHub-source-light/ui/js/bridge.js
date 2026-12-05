/* ContestHub — cầu nối pywebview. Kiểm tra ĐỦ hàm trước khi coi là sẵn sàng. */
(function () {
  const NEED_API = ['get_config', 'save_config', 'contests', 'contests_status', 'accounts',
    'save_account', 'delete_account', 'test_proxy', 'login', 'open_attempt', 'submit',
    'auto_solve', 'answers_bank', 'ai_models', 'ai_write', 'open_external', 'data_dir',
    // các API mới — thiếu thì app coi như chưa sẵn sàng và rơi về stub
    'refresh_contests', 'scan_contests', 'add_contest_from_scan', 'remove_contest',
    'contest_form', 'account_check', 'proxies', 'add_proxies', 'remove_proxy',
    'test_proxies', 'assign_proxy', 'assign_proxies_bulk', 'open_site',
    'open_verify', 'finish_verify'];

  function api() {
    const a = window.pywebview && window.pywebview.api;
    if (!a) return null;
    for (const m of NEED_API) if (typeof a[m] !== 'function') return null;
    return a;
  }

  // Hạn chờ theo từng API: một mốc chung 180s từng CẮT NGANG việc backend vẫn
  // đang chạy tốt. Mỗi số dưới đây là "số lượt gọi tuần tự × timeout" ĐO ĐƯỢC
  // từ core/contests.py, KHÔNG phải số tròn cho đẹp — đo lại thì sửa cả comment.
  // @verify-ui đo bằng mock server (timeout_cost.py): open_attempt 390s,
  // submit 630s. Nới gấp đôi để phần dư cho mạng chậm.
  const CAP_MS = {
    _default: 180000,
    // Hạn thật 25s (app_web.py:902 `until=monotonic()+25.0`) + 35s dư cho mạng
    // chậm. Trước đây 240s ⇒ treo 4 phút mà backend đã trả lỗi từ giây 25.
    contest_form: 60000,
    // Hạn backend 60s (app_web.py `s.deadline = monotonic()+60.0`) — tải câu
    // SONG SONG (core/contests.py::_fetch_questions) nên đề 20 câu xong trong
    // ~1 request chậm nhất, không phải 19 request tuần tự. 600s = 10× dư cho
    // mạng chậm; mốc này KHÔNG được cắt sớm (user bấm lại = mất thêm lượt).
    open_attempt: 600000,
    // 20 PUT × timeout=30s (contests.py:340) + POST timeout=30s (:346) = 630s.
    // Mốc này KHÔNG được cắt sớm: user thấy "lỗi" trong khi bài vẫn đang được
    // chấm = tưởng trượt rồi làm lại, mất thêm lượt.
    submit: 900000,
    // ~20 lượt tải trang × 25s + 2 lượt tìm + nhiều lô AI tuần tự
    scan_contests: 900000,
    // 8 luồng × timeout 15s mỗi proxy (store.py:780) + pool KHÔNG có trần kích
    // thước ⇒ tổng ≈ceil(N/8)×15s. Mốc cũ 300s cắt ngang khi pool >160 proxy
    // (161 ⇒ 315s), UI báo lỗi trong khi backend vẫn đang kiểm. 900s chứa 480.
    test_proxies: 900000,
    // 4 adapter song song, mỗi lượt 15-30s — nhưng app_web.py:324 có ngân sách
    // 25s ⇒ hạn thật 25s. 40s = 25s + 15s dư.
    refresh_contests: 40000,
    // AI 5 câu/lô song song × timeout 90s mỗi câu (core/auto.py:241)
    auto_solve: 600000,
  };

  window.BRIDGE = {
    caps: CAP_MS,
    ready: false,
    ok: false,
    async wait(ms = 12000) {
      const t0 = Date.now();
      while (Date.now() - t0 < ms) {
        const a = api();
        if (a) { this.ready = true; this.ok = true; return a; }
        // pywebview chưa bơm gì sau 2s => đang mở ngoài app (xem trước) -> stub ngay
        if (!window.pywebview && Date.now() - t0 > 2000) break;
        await new Promise(r => setTimeout(r, 120));
      }
      if (!window.pywebview) {
        const stub = makeStub();
        window.pywebview = { api: stub };
        this.ready = true; this.ok = false;
        return stub;
      }
      // có pywebview nhưng thiếu hàm -> chờ thêm (deadline MỚI, t0 cũ đã hết hạn)
      const t1 = Date.now();
      for (; Date.now() - t1 < ms; await new Promise(r => setTimeout(r, 150))) {
        const a = api();
        if (a) { this.ready = true; this.ok = true; return a; }
      }
      // báo RÕ thiếu hàm nào để user/dev biết đường sửa
      const apiObj = (window.pywebview && window.pywebview.api) || {};
      this.missing = NEED_API.filter(m => typeof apiObj[m] !== 'function');
      this.ready = false; this.ok = false;
      return null;
    },
    call(name, ...args) {
      const a = api();
      if (!a) return Promise.reject(new Error('cầu API chưa sẵn sàng'));
      let p;
      // hàm có thể ném NGAY (đồng bộ) thay vì trả promise ⇒ mọi chỗ dùng
      // `.then(...)` hoặc không có try sẽ chết. Luôn trả promise.
      try { p = a[name](...args); } catch (e) { return Promise.reject(e); }
      // Backend treo: pywebview có thể không bao giờ settle promise (thread chết,
      // khoá file) ⇒ spinner quay mãi. Đặt hạn để luôn có kết cục.
      // Hạn phải RỘNG HƠN thời gian chạy thật dài nhất, nếu không nó cắt một
      // việc đang chạy tốt (quét web, dò 4 cuộc thi, test cả kho proxy) và
      // người dùng thấy "không phản hồi" trong khi backend vẫn đang làm.
      const ms = CAP_MS[name] || CAP_MS._default;
      return new Promise((resolve, reject) => {
        const t = setTimeout(() => reject(new Error('bộ xử lý không phản hồi sau ' +
          Math.round(ms / 1000) + 's')), ms);
        Promise.resolve(p).then(v => { clearTimeout(t); resolve(v); },
                                e => { clearTimeout(t); reject(e); });
      });
    },
  };

  /* --- stub CHỈ để xem/đo UI ngoài pywebview --- */
  function makeStub() {
    const cfg = {
      theme: 'dark', accent: '#4C8DFF',
      provider: { base_url: 'http://127.0.0.1:20128/v1', api_key: '', model: 'glm-4.6', temperature: 0.7, max_tokens: 2200, timeout: 90 },
      ui: { density: 'compact', font_size: 13 },
    };
    // Tài khoản demo: đặt tên "MẪU" và dùng SĐT/CCCD giả để người dùng không
    // tưởng đây là dữ liệu thật của ai đó (trước đây dùng đúng SĐT/CCCD thật).
    let accounts = [
      { id: 'acc_a1', contest: 'bhtg', label: 'MẪU — BHTG (dữ liệu giả)', phone: '0900000001', password: '••••••', hasPassword: true, proxy: '' },
      { id: 'acc_a2', contest: 'qdnd', label: 'MẪU — QĐND (dữ liệu giả)', email: 'mau@example.com', password: '••••••', hasPassword: true, proxy: 'http://127.0.0.1:9050' },
      { id: 'acc_a3', contest: 'atgt', label: 'MẪU — ATGT (dữ liệu giả)', fullName: 'Nguyễn Văn Mẫu', phone: '0900000003', cccd: '000000000000', email: 'mau@example.com', unit: 'Đơn vị mẫu', proxy: '' },
    ];
    const contests = {
      contests: [
        { key: 'bhtg', name: 'Bảo hiểm tiền gửi Việt Nam 2026', origin: 'https://cuocthi.div.gov.vn', has_account: true, has_essay: false, notes: '20 câu / 15 phút, 3 lượt mỗi tuần. Đề bốc ngẫu nhiên từ kho lớn.', login_fields: [{ name: 'phone', label: 'Số điện thoại', type: 'text' }, { name: 'password', label: 'Mật khẩu', type: 'password' }] },
        { key: 'qdnd', name: 'Tìm hiểu pháp luật — Báo Quân đội nhân dân', origin: 'https://tracnghiem.qdnd.vn', has_account: true, has_essay: true, notes: '10 câu trắc nghiệm + 1 tự luận ≤500 từ. 2 lượt/kỳ.', login_fields: [{ name: 'email', label: 'Email', type: 'text' }, { name: 'password', label: 'Mật khẩu', type: 'password' }] },
        { key: 'atgt', name: 'ATGT đường bộ — Báo Dân trí (2026)', origin: 'https://antoangiaothong.dantri.com.vn', has_account: false, has_essay: true, notes: 'Không có tài khoản — chỉ cần Họ tên + SĐT + CCCD khi nộp.', login_fields: [] },
      ],
    };
    const demoQ = (i, txt, opts) => ({ index: i, content: txt, answerCount: opts.length, options: opts.map((t, k) => ({ key: 'ABCD'[k], text: t })) });
    return {
      get_config: async () => ({ ok: true, config: cfg }),
      save_config: async p => ({ ok: true, config: Object.assign(cfg, p) }),
      contests: async () => ({ ok: true, ...contests }),
      contests_status: async () => ({
        ok: true, cached: false, checkedAt: Date.now() / 1000,
        statuses: {
          bhtg: { ok: true, state: 'expired', deadline: '2026-11-20T16:59:00Z', deadline_text: '20/11/2026 23:59', detail: 'tuần 1', left: 'hết lượt' },
          qdnd: { ok: true, state: 'soon', deadline: '2026-11-29T16:59:00Z', deadline_text: '29/11/2026 23:59', detail: 'kỳ 8', left: 'còn lượt thi' },
          atgt: { ok: true, state: 'active', deadline: '2026-12-06T16:59:00Z', deadline_text: '06/12/2026 23:59', detail: 'kỳ 11/2026', left: '' },
        },
        order: ['qdnd', 'atgt', 'bhtg'],
      }),
      accounts: async () => ({ ok: true, accounts }),
      auto_solve: async (k, qs) => ({
        ok: true,
        answers: Object.fromEntries(qs.map(q => [q.id, (q.options[0] || {}).key || 'A'])),
        sources: Object.fromEntries(qs.map(q => [q.id, 'html'])),
        stats: { total: qs.length, solved: qs.length, html: qs.length, bank: 0, ai: 0, unsolved: 0 },
      }),
      answers_bank: async () => ({ ok: true, count: 0 }),
      save_account: async a => { const i = accounts.findIndex(x => x.id === a.id); if (i >= 0) accounts[i] = Object.assign(accounts[i], a); else accounts.push(Object.assign({ id: 'acc_' + Date.now() }, a)); return { ok: true }; },
      delete_account: async id => { accounts = accounts.filter(x => x.id !== id); return { ok: true }; },
      test_proxy: async p => ({ ok: true, ip: '203.0.113.42' }),
      login: async () => ({ ok: true, msg: 'đăng nhập OK — Phạm Minh Dũng, còn 3 lượt' }),
      open_attempt: async id => ({ ok: true, attemptId: 'stub_1', lanthi: '2', questions: [
        demoQ(0, 'Theo Luật Khiếu nại, hành vi “cố tình khiếu nại sai sự thật” thuộc quy định nào?', ['Là hành vi bị nghiêm cấm', 'Là hành vi được phép', 'Có thể được phép', 'Không bị ràng buộc']),
        demoQ(1, 'Thời hạn giải quyết khiếu nại lần hai với vụ việc phức tạp là bao lâu?', ['45 ngày', '60 ngày', '75 ngày', '90 ngày']),
        demoQ(2, 'Người được bảo hiểm tiền gửi là ai?', ['Cá nhân', 'Tổ chức', 'Cả hai', 'Không ai']),
      ], essayQuestion: 'Theo bạn, mỗi công dân, tổ chức cần làm gì để thực hiện hiệu quả quyền khiếu nại theo đúng pháp luật?', correctKey: '' }),
      submit: async () => ({ ok: true, msg: 'đã nộp — 3/3 đúng, 84.5s' }),
      ai_models: async () => ({ ok: true, models: ['glm-4.6', 'glm-4.5-air', 'gpt-4o-mini', 'deepseek-chat'], count: 4 }),
      ai_write: async () => ({ ok: true, text: 'Quyền khiếu nại là quyền hiến định, được cụ thể hoá tại Luật Khiếu nại năm 2011. Để thực hiện hiệu quả, mỗi công dân cần hiểu rõ đối tượng khiếu nại, tuân thủ thời hiệu 90 ngày, và kiên trì đi hết trình tự pháp luật thay vì tụ tập đông người. (bản stub để đo giao diện)' }),
      open_external: async () => ({ ok: true }),
      data_dir: async () => 'C:\\...\\ContestHub\\data',
      // ---- API mới: stub để xem UI ngoài app không bị lỗi "undefined is not a function"
      refresh_contests: async () => {
        // trả LẠI dữ liệu status thật của stub: trước đây statuses:{} làm
        // "Làm mới hạn" xoá sạch hạn đang hiển thị ở chế độ xem trước
        const st = await (async () => ({
          ok: true, cached: false, checkedAt: Date.now() / 1000,
          statuses: {
            bhtg: { ok: true, state: 'expired', deadline: '2026-11-20T16:59:00Z', deadline_text: '20/11/2026 23:59', detail: 'tuần 1', left: 'hết lượt' },
            qdnd: { ok: true, state: 'soon', deadline: '2026-11-29T16:59:00Z', deadline_text: '29/11/2026 23:59', detail: 'kỳ 8', left: 'còn lượt thi' },
            atgt: { ok: true, state: 'active', deadline: '2026-12-06T16:59:00Z', deadline_text: '06/12/2026 23:59', detail: 'kỳ 11/2026', left: '' },
          },
          order: ['qdnd', 'atgt', 'bhtg'],
        }))();
        return {
          ok: true, statuses: st.statuses, rounds: {}, current: {}, details: {}, filled: {},
          order: st.order, checkedAt: st.checkedAt, now: Date.now() / 1000, cached: false,
        };
      },
      scan_contests: async () => ({
        ok: true, found: 0, total: 0, skipped: [], errors: [], queries: 0, via: {}, ms: 0,
        candidates: [], cached: false,
      }),
      add_contest_from_scan: async (name, url) => {
        contests.contests.push({
          key: 'added_' + Date.now(), name: name || url, origin: url,
          has_account: false, has_essay: false, notes: '', login_fields: [],
          required: [], auto_fields: [], full: false, added: true,
        });
        // phải trả MẢNG contests (không phải {contests:[…]}) vì app.js gán
        // thẳng S.contests = r.contests
        return { ok: true, item: { key: 'added', name, url }, auto_supported: false,
                 contests: contests.contests };
      },
      remove_contest: async () => ({ ok: true, contests: contests.contests }),
      contest_form: async (k) => {
        // trả login_fields/required THẬT theo cuộc thi, nếu không modal tài
        // khoản ở chế độ xem trước rỗng hoàn toàn
        const c = (contests.contests || []).find(x => x.key === k) || {};
        const REQ = { bhtg: ['phone', 'password'], qdnd: ['email', 'password'],
                      atgt: ['fullName', 'phone', 'cccd', 'unit', 'round'] };
        const AUTO = { bhtg: ['weekNo'], atgt: ['round'] };
        return {
          ok: true, key: c.key || '', name: c.name || '', origin: c.origin || '',
          has_account: !!c.has_account, has_essay: !!c.has_essay, notes: c.notes || '',
          login_fields: c.login_fields || [], required: REQ[c.key] || [],
          auto_fields: AUTO[c.key] || [], full: c.key === 'qdnd',
          rounds: c.key === 'atgt'
            ? [{ value: 'thi-trac-nghiem-atgt-thang-11-2026', label: 'Kỳ 11/2026',
                 state: 'active', running: true },
               { value: 'thi-trac-nghiem-atgt-thang-10-2026', label: 'Kỳ 10/2026',
                 state: 'expired', running: false }]
            : [],
          current: c.key === 'atgt' ? 'thi-trac-nghiem-atgt-thang-11-2026' : '',
        };
      },
      account_check: async () => ({ ok: true, complete: true, missing: [], missing_labels: [] }),
      proxies: async () => ({ ok: true, items: [], count: 0, alive: 0, dead: 0, untested: 0 }),
      add_proxies: async () => ({ ok: true, added: 0, items: [] }),
      remove_proxy: async () => ({ ok: true }),
      test_proxies: async () => ({ ok: true, items: [], alive: 0, dead: 0, tested: 0, untested: 0 }),
      assign_proxy: async () => ({ ok: true, proxy: '' }),
      assign_proxies_bulk: async () => ({ ok: true, assigned: [], errors: [], count: 0, missing: 0 }),
      open_site: async () => ({ ok: true }),
      open_verify: async () => ({ ok: true }),
      finish_verify: async () => ({ ok: true, msg: 'Đã xác minh trong bản xem trước.' }),
    };
  }
})();
