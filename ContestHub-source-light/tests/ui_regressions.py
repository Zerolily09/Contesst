"""Kiểm UI bằng Chrome thật + API offline. Chạy: python -m unittest tests.ui_regressions -v"""
from pathlib import Path
import json
import unittest
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CHROME = r'C:/Program Files/Google/Chrome/Application/chrome.exe'
CONTESTS = [
    {'key':'atgt','name':'ATGT test','has_account':True,'has_essay':True,'notes':'5 trắc nghiệm'},
    {'key':'bhtg','name':'BHTG test','has_account':True,'has_essay':False},
]
ACCOUNTS = [{'id':'a','contest':'atgt','label':'Chậm'},
            {'id':'c','contest':'bhtg','label':'Nhanh'}]


def script():
    return f"""(()=>{{
      window.__log=[];
      const wait=ms=>new Promise(r=>setTimeout(r,ms));
      const api={{}};
      for (const name of {json.dumps([
        'save_account','delete_account','test_proxy','login','answers_bank',
        'ai_models','ai_write','open_external','data_dir','refresh_contests',
        'scan_contests','add_contest_from_scan','remove_contest','contest_form',
        'add_proxies','remove_proxy','test_proxies','assign_proxy','assign_proxies_bulk',
        'open_site','open_verify','finish_verify'
      ])}) api[name]=async()=>({{ok:true,items:[]}});
      api.get_config=async()=>({{ok:true,config:{{provider:{{api_key:'',hasApiKey:true}}}}}});
      api.contests=async()=>({{ok:true,contests:{json.dumps(CONTESTS)}}});
      api.accounts=async()=>({{ok:true,accounts:{json.dumps(ACCOUNTS)}}});
      api.proxies=async()=>({{ok:true,items:[]}});
      api.contests_status=async()=>({{ok:true,statuses:{{}}}});
      api.account_check=async()=>({{ok:true,complete:true}});
      api.auto_solve=async()=>({{ok:true,answers:{{}},sources:{{}},stats:{{}}}});
      api.submit=async(id,attempt,payload)=>{{
        window.__log.push({{name:'submit',payload}});
        return {{ok:true,msg:'stub nhận — KHÔNG NỘP THẬT'}};
      }};
      api.save_config=async(p)=>{{window.__log.push({{name:'save_config',provider:p.provider||null}});
        throw new Error('offline_test')}};
      api.open_attempt=async()=>({{ok:false,msg:'Offline fixture chưa chọn đề'}});
      window.pywebview={{api}};
    }})();"""


class OfflineUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=CHROME, headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.p = self.browser.new_page()
        self.errors = []
        self.p.on('pageerror', lambda e: self.errors.append(str(e)))
        self.p.route('http**/*', lambda r: r.abort())
        self.p.add_init_script(script())
        self.p.goto((ROOT/'ui'/'index.html').as_uri())
        self.p.wait_for_function('window.__booted===true')
        self.p.evaluate(f"""()=>{{
          S.cfg={{}}; S.contests={json.dumps(CONTESTS)};
          S.accounts={json.dumps(ACCOUNTS)}; S._contestsLoaded=true; go('contests');
        }}""")

    def tearDown(self):
        self.p.close()

    def test_slow_open_never_paints_over_fast_confirm(self):
        self.p.evaluate("""()=>{
          window.confirm=()=>true;
          window.pywebview.api.open_attempt=async id=>{
            await new Promise(r=>setTimeout(r,id==='a'?500:0));
            const text=id==='a'?'ĐỀ CHẬM':'ĐỀ NHANH';
            return {ok:true,attemptId:id,questions:[{index:0,content:text,options:[{key:'A',text:'A'}]}]};
          };
          window.__done = Promise.all([startExam('atgt'),startExam('bhtg')]);
          window.__done.then(()=>window.__settled=true);
        }""")
        self.p.wait_for_function('!!window.__settled')
        self.assertEqual('c',self.p.evaluate('S.acc.id'))
        self.assertIn('ĐỀ NHANH',self.p.locator('#exam-body').inner_text())
        self.assertEqual([], self.errors)

    def test_existing_essay_cancel_back_keeps_view(self):
        self.p.evaluate("""()=>{
          Object.assign(S,{acc:S.accounts[0],attempt:{essays:[{id:900,title:'Tự luận offline'}]},essays:{900:'Bài đã gõ'},answers:{},essay:''});
          confirm=()=>false; go('exam'); document.querySelector('#btn-back').click();
        }""")
        self.assertEqual('exam',self.p.evaluate('S.view'))
        self.assertEqual('Bài đã gõ',self.p.evaluate('S.essays[900]'))

    def test_essay_survives_render_and_submit_payload(self):
        self.p.evaluate("""()=>{
          Object.assign(S,{acc:S.accounts[0],attempt:{slug:'offline',multipleChoice:[{id:200,
            title:'Trắc nghiệm',options:[{id:543,text:'Đáp án A'},{id:544,text:'B'}]}],essays:[{id:900,title:'Tự luận offline'}]},
            essays:{900:'Đang viết'},answers:{},examStartedAt:Date.now()-47000});
          go('exam');renderExam();document.querySelector('.q-opt').click();
          const ta=document.querySelector('.essay-ta');ta.value='Đang viết';ta.dispatchEvent(new Event('input'));
          renderExam();confirm=()=>true;document.querySelector('#btn-submit').click();
        }""")
        self.p.wait_for_function('!!window.__log.find(x=>x.name==="submit")')
        args=self.p.evaluate('__log.find(x=>x.name==="submit").payload')
        self.assertEqual('Đang viết',args['essays']['900'])
        self.assertGreaterEqual(args['examTime'],47)
        self.assertIsInstance(args['examTime'],int)
        self.assertEqual({'id':543,'optionId':543,'text':'Đáp án A'},args['answers']['200'])
        self.assertEqual('Đang viết',self.p.input_value('.essay-ta'))
        self.p.wait_for_function('S.view==="contests"')

    def test_stale_ai_does_not_paint_new_and_bar_untouched(self):
        self.p.evaluate("""()=>{
          Object.assign(S,{acc:S.accounts[0],attempt:{multipleChoice:[{id:800,title:'cũ',options:[]}]},
            examSeq:1,sources:{},suggested:{},answers:{}});
          go('exam');
          window.pywebview.api.auto_solve=()=>new Promise(r=>window.resolveOld=()=>r({ok:true,
            answers:{'800':'A'},sources:{'800':'ai'},stats:{}}));
          autoSolve(1); S.attempt={multipleChoice:[{id:800,title:'mới',options:[]}]};S.examSeq=2;resolveOld();
        }""")
        self.p.wait_for_timeout(80)
        self.assertNotIn('A',self.p.evaluate('S.answers'))
        self.assertEqual([],self.errors)

    def test_back_during_open_abandons_response(self):
        self.p.evaluate("""()=>{
          confirm=()=>true;
          window.pywebview.api.open_attempt=()=>new Promise(r=>window.resolveLate=()=>r({
            ok:true,attemptId:'trễ',questions:[{index:0,content:'PHẢN HỒI TRỄ',options:[]}]
          }));
          startExam('atgt');
          setTimeout(()=>document.querySelector('#btn-back').click(),10);
          setTimeout(()=>resolveLate(),100);
        }""")
        self.p.wait_for_timeout(300)
        self.assertEqual('contests',self.p.evaluate('S.view'))
        self.assertIsNone(self.p.evaluate('S.attempt'))
        self.assertNotIn('PHẢN HỒI TRỄ',self.p.locator('body').inner_text())
        self.assertEqual([],self.errors)

    def test_cancel_second_confirm_keeps_first_exam_intact(self):
        self.p.evaluate("""()=>{
          window.__n=0;
          window.confirm=()=>{window.__n++; return window.__n===1;};
          window.pywebview.api.open_attempt=async id=>{
            window.__log.push({name:'open',id});
            return {ok:true,attemptId:id,questions:[{index:0,content:'DE '+id,options:[{key:'A',text:'A'}]}]};
          };
          window.__done=Promise.all([startExam('atgt'),startExam('bhtg')]);
          window.__done.then(()=>window.__settled=true);
        }""")
        self.p.wait_for_function('!!window.__settled')
        # confirm lần 2 bị huỷ -> KHÔNG được mở đề thứ hai
        self.assertEqual(['a'], [x['id'] for x in self.p.evaluate('__log')
                                 if x['name'] == 'open'])
        # và màn thi của lần 1 phải còn nguyên (không bị dựng lại rỗng)
        self.assertEqual('exam', self.p.evaluate('S.view'))
        self.assertIsNotNone(self.p.evaluate('S.attempt'))
        self.assertEqual([], self.errors)

    def test_server_without_confirm_keeps_exam_screen(self):
        self.p.evaluate("""()=>{
          window.pywebview.api.submit=async()=>({ok:false,msg:'server không xác nhận'});
          Object.assign(S,{acc:S.accounts[0],attempt:{slug:'missing',multipleChoice:[
            {id:316,title:'q',options:[{id:543,text:'A'}]}]},answers:{},examStartedAt:Date.now()});
          go('exam');renderExam();
          document.querySelector('.q-opt').click();
          document.querySelector('#btn-submit').click();
        }""")
        self.p.wait_for_timeout(400)
        # server KHÔNG xác nhận → phải ở lại màn thi, không tự về danh sách
        self.assertEqual('exam', self.p.evaluate('S.view'))
        self.assertEqual([], self.errors)

    def test_models_error_releases_button(self):
        self.p.evaluate("()=>document.querySelector('#btn-load-models').click()")
        self.p.wait_for_function('!!window.__log.find(x=>x.name==="save_config")')
        self.assertFalse(self.p.locator('#btn-load-models').is_disabled())
        self.assertNotIn('api_key',
          self.p.evaluate('__log.find(x=>x.name==="save_config").provider'))

    def test_submit_reports_learned_bank_count(self):
        """Kho đáp án học được mấy câu phải hiện ra — trước đây con số có trong
        response nhưng UI im lặng ⇒ học 0 câu (lỗi) cũng không ai thấy."""
        self.p.evaluate("""()=>{
          window.pywebview.api.submit=async()=>({ok:true,msg:'nộp xong',learned:3});
          Object.assign(S,{acc:S.accounts[0],attempt:{slug:'offline',multipleChoice:[
            {id:200,title:'Trắc nghiệm',options:[{id:543,text:'Đáp án A'}]}]},answers:{},examStartedAt:Date.now()});
          go('exam');renderExam();
          document.querySelector('.q-opt').click();
          confirm=()=>true;document.querySelector('#btn-submit').click();
        }""")
        self.p.wait_for_function('!!document.querySelector("#toast-wrap").textContent.includes("kho đáp án")')
        self.assertIn('+3 câu', self.p.locator('#toast-wrap').inner_text())
        self.assertEqual([], self.errors)

    def test_clean_cached_scan_is_not_retried(self):
        """Ngược lại: cache KHÔNG có errors thì không được quét lại — quét lại
        tốn mạng và 30–150s mà không đổi kết quả."""
        self.p.evaluate("""()=>{
          window.__scanCalls=[];
          window.pywebview.api.scan_contests=async(useAi,force)=>{
            window.__scanCalls.push(force);
            return {ok:true,cached:true,age:120,candidates:[],total:2,found:0,
                    skipped:[],errors:[]};
          };
        }""")
        self.p.evaluate("()=>runScan(false)")
        self.p.wait_for_function('window.__scanCalls.length>=1')
        self.p.wait_for_timeout(300)
        self.assertEqual([False], self.p.evaluate('window.__scanCalls'))
        self.assertEqual([], self.errors)

    def test_contest_form_failure_still_enforces_required_fields(self):
        """`contest_form` trả ok=false khi dò kỳ thi lỗi mạng (app_web.py:869 —
        envelope đúng, `@core` sửa). `required`/`login_fields` là metadata TĨNH
        của adapter, không phụ thuộc mạng. Nếu UI chỉ cache form khi r.ok thì
        validate rơi về required=[] ⇒ lưu được tài khoản THIẾU mật khẩu."""
        self.p.evaluate("""()=>{
          window.__saved=[];
          window.pywebview.api.contest_form=async()=>({ok:false,
            discover_detail:'không dò được: mạng lỗi', rounds:[],
            required:['password'],
            login_fields:[{name:'password',label:'Mật khẩu',type:'password'}]});
          window.pywebview.api.save_account=async acc=>{window.__saved.push(acc);
            return {ok:true};};
        }""")
        self.p.evaluate("""()=>{
          openAccModal(null,'atgt');
          const p=document.querySelector('#acc-fields [data-f="password"]');
          if (p) p.value='';
          document.querySelector('#modal-acc-save').click();
        }""")
        self.p.wait_for_timeout(500)
        self.assertEqual([], self.p.evaluate('window.__saved'),
                         'đã lưu tài khoản thiếu mật khẩu dù form ok=false')
        self.assertIn('Còn thiếu', self.p.locator('#toast-wrap').inner_text())
        self.assertEqual([], self.errors)

    def test_boot_error_shows_status_text(self):
        """`#app-state` không tồn tại trong index.html ⇒ lỗi khởi động im lặng.
        Phải dùng #status-text (đã có sẵn)."""
        self.p.evaluate("()=>setStatus('lỗi khởi động', false)")
        self.assertEqual('lỗi khởi động', self.p.locator('#status-text').inner_text())
        self.assertEqual([], self.errors)

    def test_null_elements_in_server_arrays_do_not_kill_render(self):
        """Server trả mảng lẫn `null` (file data hỏng / adapter đổi shape):
        `c.key` ném TypeError ⇒ tab cuộc thi trắng, tab proxy trắng, tab quét
        trắng. Lọc 1 lần ở nguồn, không chết tab nào."""
        self.p.evaluate("""()=>{
          S.contests=[null,{key:'bhtg',name:'BHTG',origin:'https://x'},{key:'atgt'}];
          S.accounts=[null,{id:'a',contest:'bhtg',label:'A'}];
          S.proxies=[null,{id:'p1',masked:'1.2.3.4:80'}];
          renderContests(); renderAccounts(); renderProxies();
          go('scan');
          window.pywebview.api.scan_contests=async()=>({ok:true,candidates:[null,{verdict:'tot',
            title:'T',host:'h',url:'https://h/'}],total:2,found:1,skipped:[null],errors:[null]});
          return runScan(false);
        }""")
        self.p.wait_for_timeout(600)
        self.assertEqual([], self.errors, 'một mảng lẫn null làm hỏng render')
        self.assertIn('BHTG', self.p.locator('#contest-grid').inner_text())
        self.assertIn('A', self.p.locator('#account-list').inner_text())
        self.assertIn('1.2.3.4', self.p.locator('#px-list').inner_text())


    def test_proxy_pool_not_wiped_when_backend_fails(self):
        """Backend lỗi/mất mạng ⇒ GIỮ kho proxy cũ. Xoá sạch ⇒ user tưởng
        mất hết proxy (giống loadAccounts đã giữ danh sách cũ)."""
        self.p.evaluate("""()=>{
          S.proxies=[{id:'p1',masked:'1.2.3.4:80'}];
          window.pywebview.api.proxies=async()=>{throw new Error('mất kết nối');};
          return loadProxies();
        }""")
        self.p.wait_for_timeout(300)
        self.assertEqual([], self.errors)
        self.assertEqual(1, self.p.evaluate('S.proxies.length'))
        self.assertIn('1.2.3.4', self.p.locator('#px-list').inner_text())


    def test_refresh_contests_not_overwritten_by_stale_status(self):
        """refreshContests ghi hạn MỚI; loadStatus bay từ trước đáp về sau KHÔNG
        được ghi đè ⇒ nút "Làm bài" không bật lại cho cuộc thi đã đóng."""
        self.p.evaluate("""()=>{
          window.pywebview.api.contests_status=async()=>{
            await new Promise(r=>setTimeout(r,400));
            return {ok:true,statuses:{atgt:{ok:true,state:'active',left:'còn lượt thi'}}};
          };
          window.pywebview.api.refresh_contests=async()=>({ok:true,checkedAt:Date.now()/1000,
            statuses:{atgt:{ok:true,state:'expired',left:'hết lượt'}},order:[]});
        }""")
        self.p.evaluate("()=>{ loadStatus(false); refreshContests(); }")
        self.p.wait_for_timeout(1200)
        self.assertEqual('expired', self.p.evaluate('S.status.atgt.state'))
        self.assertEqual([], self.errors)


class ApiBridgeContract(unittest.TestCase):
    """Cầu nối tĩnh: mọi tên trong `NEED_API` phải là method thật của `Api`, và
    mọi `BRIDGE.call('x')` phải có thật. Không cần browser nên chạy trong ~1ms.
    Bắt được lỗi đổi tên một bên — trước đây nút chết âm thầm (chỉ toast).

    KHÔNG `import app_web`: import nó dựng `Store()`/`ProxyPool()` trên
    `data\\` thật (xem app_web.py:53). Đọc mã nguồn bằng regex là đủ."""

    @staticmethod
    def _api_methods():
        import re
        src = (ROOT / 'app_web.py').read_text(encoding='utf-8')
        body = re.search(r'^class Api\b.*?(?=^class |^def )', src, re.S | re.M)
        assert body, 'không thấy class Api trong app_web.py'
        return set(re.findall(r'^    def ([A-Za-z][A-Za-z0-9_]*)\(', body.group(0), re.M))

    def test_every_needed_api_exists(self):
        import re
        need = re.search(r'const NEED_API = \[(.*?)\];',
                         (ROOT / 'ui' / 'js' / 'bridge.js').read_text(encoding='utf-8'),
                         re.S).group(1)
        names = re.findall(r"'([A-Za-z0-9_]+)'", need)
        self.assertTrue(names, 'NEED_API rỗng — regex sai')
        self.assertEqual([], sorted(set(names) - self._api_methods()))

    def test_every_call_site_names_a_real_api(self):
        import re
        js = ((ROOT / 'ui' / 'js' / 'app.js').read_text(encoding='utf-8')
              + (ROOT / 'ui' / 'js' / 'bridge.js').read_text(encoding='utf-8')
              + (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8'))
        called = set(re.findall(r"BRIDGE\.call\(\s*'([A-Za-z0-9_]+)'", js))
        called |= set(re.findall(r"pywebview\.api\.([A-Za-z0-9_]+)\s*\(", js))
        self.assertTrue(called, 'không tìm được lời gọi nào — regex sai')
        self.assertEqual([], sorted(called - self._api_methods()))


    def _backend_budget(self, method):
        """Đọc ngân sách thời gian backend tự đặt cho 1 lần gọi `Api.<method>`:
        `until=monotonic()+NN.0` / `s.deadline = ... + NN.0`. Trả None nếu không có."""
        import re
        src = (ROOT / 'app_web.py').read_text(encoding='utf-8')
        body = re.search(r'^class Api\b.*?(?=^class |^def )', src, re.S | re.M)
        self.assertTrue(body, 'không thấy class Api trong app_web.py')
        m = re.search(r'^    def %s\(.*?(?=^    def )' % method, body.group(0),
                      re.S | re.M)
        self.assertTrue(m, 'không thấy Api.%s' % method)
        b = re.search(r'(?:until|s\.deadline|end)\s*=\s*[^+\n]*\+\s*([0-9.]+)',
                      m.group(0))
        return float(b.group(1)) if b else None

    def _cap_ms(self, name):
        import re
        src = (ROOT / 'ui' / 'js' / 'bridge.js').read_text(encoding='utf-8')
        cap = re.search(r'CAP_MS\s*=\s*\{(.*?)\n  \};', src, re.S)
        self.assertTrue(cap, 'không thấy CAP_MS trong bridge.js')
        m = re.search(r'%s:\s*(\d+)' % name, cap.group(1))
        self.assertTrue(m, '%s không có mốc riêng trong CAP_MS' % name)
        return int(m.group(1))

    def test_caps_match_backend_time_budget(self):
        """Mốc chờ của bridge phải vừa RỘNG hơn ngân sách backend (để không cắt
        ngang việc đang chạy tốt) vừa HẸP (để user không ngồi nhìn spinner 5 phút
        khi backend đã trả lỗi từ giây 25). Đọc ngân sách thật từ app_web.py."""
        for method, name in (('contest_form', 'contest_form'),
                             ('refresh_contests', 'refresh_contests')):
            budget = self._backend_budget(method)
            self.assertIsNotNone(budget, '%s không có ngân sách thời gian' % method)
            cap = self._cap_ms(name)
            self.assertGreater(cap, budget * 1000,
                               '%s: mốc %dms phải rộng hơn ngân sách %.1fs'
                               % (name, cap, budget))
            self.assertLessEqual(cap, budget * 1000 + 120_000,
                                 '%s: mốc %dms lỏng quá so với ngân sách %.1fs'
                                 % (name, cap, budget))

    def test_submit_cap_stays_wide(self):
        """`submit` cố ý cắt RỘNG: user thấy "lỗi" trong khi bài vẫn đang được
        chấm = tưởng trượt rồi làm lại = mất thêm lượt thi."""
        self.assertGreaterEqual(self._cap_ms('submit'), 900_000)
        self.assertGreaterEqual(self._cap_ms('open_attempt'), 600_000)


if __name__ == '__main__':
    unittest.main(verbosity=2)
