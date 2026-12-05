# -*- coding: utf-8 -*-
"""Regression tests offline: khÃ´ng má»Ÿ Ä‘á», khÃ´ng ná»™p bÃ i, khÃ´ng ghi data tháº­t."""
import copy
import io
import os
import ssl
import subprocess
import tempfile
import urllib.request

import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app_web
from core.contests import ATGT
from core.store import Session, parse_proxy_line


class MemoryStore:
    def __init__(self):
        self.accounts = [{"id": "a1", "contest": "bhtg", "phone": "p",
                          "password": "account-secret", "proxy": "http://u:pw@h:8080"}]
        self.cfg = copy.deepcopy(app_web._store.cfg)
        self.cfg["provider"]["api_key"] = "test-sentinel-key"

    def save_cfg(self, p):
        app_web.Store._merge(self.cfg, self.cfg, p)
        return self.cfg

    def upsert_account(self, a):
        acc = next(x for x in self.accounts if x["id"] == a["id"])
        acc.update(a)
        return acc

    def fill_account_fields(self, contest, apply_fn):
        n = 0
        for a in self.accounts:
            if a.get("contest") != contest:
                continue
            patch = apply_fn(a)
            if patch:
                a.update(patch)
                n += 1
        return n


class MemoryPool:
    url = "http://http-user:proxy-pass@127.0.0.1:3128"
    pid = "px_test"

    def by_url(self, url):
        return {"id": self.pid, "url": self.url} if url == self.url else {}

    def get(self, pid):
        return {"id": self.pid, "url": self.url} if pid == self.pid else {}

    def describe(self):
        return [{"id": self.pid, "masked": "masked-only", "alive": True, "checkedAt": 1}]
        
    def sync_usage(self, accounts):
        pass


class FakeSession:
    def get(self, url, **kwargs):
        return 200, url, "<html>same</html>"

    def request(self, *args, **kwargs):
        self.request_args = (args, kwargs)
        return self.code, args[1], self.response


class CoreRegressionTests(unittest.TestCase):
    def setUp(self):
        self.old_store, self.old_pool = app_web._store, app_web._pool
        app_web._store, app_web._pool = MemoryStore(), MemoryPool()
        self.api = app_web.Api()

    def tearDown(self):
        app_web._store, app_web._pool = self.old_store, self.old_pool

    def test_config_never_exports_or_erases_saved_key(self):
        body = json.dumps(self.api.get_config())
        self.assertNotIn("test-sentinel-key", body)
        self.assertTrue(self.api.get_config()["config"]["provider"]["hasApiKey"])
        self.api.save_config({"provider": {"api_key": "", "model": "test"}})
        self.assertEqual("test-sentinel-key", app_web._store.cfg["provider"]["api_key"])

    def test_accounts_only_export_proxy_pid(self):
        app_web._store.accounts[0]["proxy"] = app_web._pool.url
        self.api.accounts()
        body = json.dumps(self.api.accounts())
        self.assertNotIn("proxy-pass", body)
        self.assertEqual(app_web._pool.pid, body and self.api.accounts()["accounts"][0]["proxy"])

    def test_save_pid_keep_external_and_explicit_clear(self):
        a = {"id": "a1", "contest": "bhtg", "proxy": "px_test"}
        r = self.api.save_account(a)
        self.assertTrue(r["ok"], r)
        self.assertEqual(MemoryPool.url, app_web._store.accounts[0]["proxy"])
        app_web._store.accounts[0]["proxy"] = "http://old:pw@old:9999"
        self.api.save_account({"id": "a1", "contest": "bhtg", "proxy": "",
                               "clear_proxy": False, "password": "â€¢â€¢â€¢â€¢â€¢â€¢"})
        self.assertEqual("http://old:pw@old:9999", app_web._store.accounts[0]["proxy"])
        self.api.save_account({"id": "a1", "contest": "bhtg", "proxy": "", "clear_proxy": True})
        self.assertEqual("", app_web._store.accounts[0]["proxy"])

    def test_assign_proxy_pid_preserves_password(self):
        # backend cáº§n URL tháº­t; nÃ³ khÃ´ng pháº£i lÃ  public listing
        app_web._pool.get = lambda pid: {"id": pid, "url": MemoryPool.url} if pid == "px_test" else {}
        with patch.object(MemoryStore, "upsert_account", MemoryStore.upsert_account, create=True):
            r = self.api.assign_proxy("a1", proxy_id="px_test")
        self.assertTrue(r["ok"])
        self.assertEqual(MemoryPool.url, app_web._store.accounts[0]["proxy"])

    def test_assignment_response_never_exports_proxy_password(self):
        r = self.api.assign_proxy("a1", proxy_id="px_test")
        self.assertNotIn(MemoryPool.url, json.dumps(r))
        r = self.api.assign_proxy("a1", auto=True)
        self.assertNotIn(MemoryPool.url, json.dumps(r))

    def test_external_proxy_public_round_trip_keeps_original(self):
        original = app_web._store.accounts[0]["proxy"]
        public = self.api.accounts()["accounts"][0]
        self.assertNotIn(original, json.dumps(public))
        self.assertTrue(public["customProxy"])
        r = self.api.save_account(public)
        self.assertTrue(r["ok"], r)
        self.assertEqual(original, app_web._store.accounts[0]["proxy"])

    def test_atgt_rejects_echo_with_wrong_question_id(self):
        r, _ = self._submit('1:{"error":null,"data":{"answers":{"999":{"id":543,"text":"A"}}}}')
        self.assertFalse(r["ok"])

    def test_atgt_rejects_string_error_even_with_echo(self):
        r, _ = self._submit('1:{"error":"denied","data":{"answers":{"316":{"id":543,"text":"A"}}}}')
        self.assertFalse(r["ok"])

    def test_atgt_rejects_html_containing_answer_ids(self):
        r, _ = self._submit('<html><script>{"id":543}</script></html>')
        self.assertFalse(r["ok"])

    def test_atgt_no_echo_keeps_attempt_for_manual_check(self):
        r, _ = self._submit('1:{"error":null,"data":{}}')
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("partial"), r)

    def test_proxy_space_form_retains_credentials(self):
        self.assertEqual("http://user:real_password@127.0.0.1:8080",
                         parse_proxy_line("127.0.0.1:8080 user:real_password"))

    def test_invalid_proxy_scheme_never_sends_request(self):
        s = Session("ftp://127.0.0.1:8080")
        self.assertEqual(0, s.request("GET", "https://example.test")[0])
        self.assertIn("ERR", s.request("GET", "https://example.test")[2])

    def _submit(self, response, exam_time=22):
        f = FakeSession()
        f.code, f.response = 200, response
        c = ATGT(f, {"fullName": "N", "phone": "1", "cccd": "2", "unit": "X"})
        c._act_cache = "a" * 40
        answers = {"answers": {"316": {"id": 543, "text": "A"}},
                   "essays": {"900": {"text": "BÃ i tá»± luáº­n test"}}, "examTime": exam_time}
        r = c.submit({"slug": "test"}, answers)
        body = json.loads(f.request_args[0][2].decode())
        return r, body[1]

    def test_atgt_never_claims_success_without_echo(self):
        self.assertFalse(self._submit('1:{"error":null,"data":{}}')[0]["ok"])
        self.assertTrue(self._submit('1:{"error":null,"data":{}}')[0].get("partial"))
        self.assertFalse(self._submit('1:{"error":{"message":"denied"},"data":null}')[0]["ok"])
        self.assertTrue(self._submit('1:{"error":null,"data":{"answers":{"316":{"id":543,"text":"A"}}}}')[0]["ok"])

    def test_atgt_sends_measured_time_and_essay(self):
        r, p = self._submit('1:{"error":null,"data":{"answers":{"316":{"id":543,"text":"A"}}}}', 45)
        self.assertTrue(r["ok"])
        self.assertEqual(45, p["examTime"])
        self.assertEqual("BÃ i tá»± luáº­n test", p["answers"]["900"]["text"])
        self.assertNotIn("essays", p)


class LearnBankTests(unittest.TestCase):
    """Kho Ä‘Ã¡p Ã¡n pháº£i há»c Ä‘Æ°á»£c cÃ¢u ATGT (gá»­i TEXT) â€” trÆ°á»›c Ä‘Ã¢y há»c 0 cÃ¢u im láº·ng.

    ATGT gá»­i Ä‘Ã¡p Ã¡n lÃ  NGUYÃŠN VÄ‚N phÆ°Æ¡ng Ã¡n, app Ä‘á» xuáº¥t lÃ  CHá»® CÃI.
    So raw text vá»›i chá»¯ cÃ¡i luÃ´n lá»‡ch â‡’ ATGT khÃ´ng bao giá» há»c Ä‘Æ°á»£c gÃ¬.
    """

    def setUp(self):
        import core.auto as auto
        self.auto = auto
        self.tmp = tempfile.TemporaryDirectory()
        self.old_bank = auto.BANK_FILE
        auto.BANK_FILE = Path(self.tmp.name) / "answers.json"
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, auto, "BANK_FILE", self.old_bank)

    ATGT_Q = [{"id": "316",
               "text": "Xe nÃ o Ä‘Æ°á»£c phÃ©p Ä‘i vÃ o Ä‘Æ°á»ng cao tá»‘c?",
               "options": [{"key": "A", "text": "Xe con (E), xe mÃ´ tÃ´ (D)."},
                           {"key": "B", "text": "KhÃ´ng Ä‘Æ°á»£c vÆ°á»£t."}]}]

    def test_atgt_learns_from_answer_text(self):
        n = self.auto.learn(self.ATGT_Q, {"316": "Xe con (E), xe mÃ´ tÃ´ (D)."},
                             "atgt", {"316": "html"}, expected_keys={"316": "A"})
        self.assertEqual(1, n)
        self.assertEqual(1, self.auto.bank_size())

    def test_learned_atgt_answer_is_used_next_time(self):
        self.auto.learn(self.ATGT_Q, {"316": "Xe con (E), xe mÃ´ tÃ´ (D)."},
                        "atgt", {"316": "html"}, expected_keys={"316": "A"})
        r = self.auto.solve("atgt", "ATGT", self.ATGT_Q, {}, use_ai=False)
        self.assertEqual({"316": "A"}, r["answers"])
        self.assertEqual("bank", r["sources"]["316"])

    def test_user_edited_answer_is_not_learned(self):
        n = self.auto.learn(self.ATGT_Q, {"316": "KhÃ´ng Ä‘Æ°á»£c vÆ°á»£t."},
                             "atgt", {"316": "html"}, expected_keys={"316": "A"})
        self.assertEqual(0, n)
        self.assertEqual(0, self.auto.bank_size())

    def test_ai_guess_is_not_learned(self):
        n = self.auto.learn(self.ATGT_Q, {"316": "Xe con (E), xe mÃ´ tÃ´ (D)."},
                             "atgt", {"316": "ai"}, expected_keys={"316": "A"})
        self.assertEqual(0, n)

    def test_letter_answer_still_learns(self):
        q = [{"id": "1", "text": "CÃ¢u há»i",
              "options": [{"key": "A", "text": "A"}, {"key": "B", "text": "B"}]}]
        n = self.auto.learn(q, {"1": "A"}, "qdnd", {"1": "html"},
                            expected_keys={"1": "A"})
        self.assertEqual(1, n)


class RealStorageTests(unittest.TestCase):
    def test_store_files_and_public_apis_are_separated(self):
        import core.store as store
        old_paths = (store.ACC_FILE, store.CFG_FILE)
        old = (app_web._store, app_web._pool)
        with tempfile.TemporaryDirectory() as td:
            try:
                file_path = Path(td) / 'accounts.json'
                store.ACC_FILE, store.CFG_FILE = file_path, Path(td) / 'config.json'
                st = store.Store()
                raw = 'http://test-proxy-user:test-sentinel-proxy-password@127.0.0.1:3128'
                st.accounts = [{'id':'a','contest':'bhtg', 'phone':'0900000000',
                                'password':'test-sentinel-account-password', 'proxy':raw}]
                st.save_accounts()
                disk = json.loads(file_path.read_text(encoding='utf-8'))
                self.assertEqual(raw, disk[0]['proxy'])
                app_web._store, app_web._pool = st, MemoryPool()
                app_web._pool.url = raw
                out = json.dumps(app_web.Api().accounts())
                self.assertNotIn('test-sentinel-proxy-password', out)
                self.assertNotIn('test-sentinel-account-password', out)
                self.assertNotIn('@127.0.0.1:3128', out.split('"proxyMasked":', 1)[0])
                st.cfg = {'provider': {'api_key': 'test-sentinel-api-key'}}
                cfg = app_web.Api().get_config()
                self.assertNotIn('test-sentinel-api-key', json.dumps(cfg))
                self.assertTrue(cfg['config']['provider']['hasApiKey'])
            finally:
                store.ACC_FILE, store.CFG_FILE = old_paths
                app_web._store, app_web._pool = old


class ScannerYearTests(unittest.TestCase):
    """NÄƒm trong scanner pháº£i theo mÃ¡y Ä‘ang cháº¡y, khÃ´ng hard-code 2026."""

    def test_queries_and_stale_years_follow_current_year(self):
        import datetime
        from core import scanner
        y = datetime.date.today().year
        self.assertEqual(y, scanner.CURRENT_YEAR)
        self.assertTrue(any(str(y) in q for q in scanner.QUERIES))
        self.assertIn(str(y - 1), scanner.STALE_YEARS)
        self.assertNotIn(str(y), scanner.STALE_YEARS)

    def test_old_year_penalised_current_year_rewarded(self):
        from core import scanner
        y = scanner.CURRENT_YEAR
        old = scanner.score_text(f"cuá»™c thi trá»±c tuyáº¿n nÄƒm {y - 2}", "cuá»™c thi")
        cur = scanner.score_text(f"cuá»™c thi trá»±c tuyáº¿n nÄƒm {y}", "cuá»™c thi")
        self.assertLess(old["score"], cur["score"])


class FakeContest:
    """Cuá»™c thi giáº£: discover tráº£ vá» 1 ká»³, status luÃ´n active."""
    key = "fake_ct"
    rounds = [{"value": "k2", "label": "Ká»³ 2", "state": "active", "running": True}]

    def __init__(self, session=None, account=None):
        self.acc = account or {}

    def discover(self):
        return {"ok": True, "rounds": list(self.rounds), "current": "k2",
                "filled": {}, "detail": "ok"}

    def status(self):
        return {"ok": True, "state": "active", "deadline": "", "detail": ""}


class RefreshRoundsCacheTests(unittest.TestCase):
    """'LÃ m má»›i' pháº£i Ä‘áº©y ká»³ Má»šI vÃ o cache Ä‘á»ƒ select ká»³ trong form tÃ i khoáº£n
    khÃ´ng cÃ²n hiá»‡n ká»³ cÅ© (bug: vÃ²ng láº·p gÃ¡n `r` nhÆ°ng khÃ´ng ghi cache)."""

    def setUp(self):
        self.old_reg = dict(app_web.REGISTRY)
        self.old_store = app_web._store
        # chá»‰ giá»¯ cuá»™c thi giáº£ â†’ contests_status() khÃ´ng gá»i máº¡ng tháº­t
        app_web.REGISTRY.clear()
        app_web.REGISTRY["fake_ct"] = FakeContest
        app_web._store = MemoryStore()
        app_web._rounds_cache.clear()
        app_web._rounds_cache["fake_ct"] = [{"value": "k1", "label": "Ká»³ 1"}]

    def tearDown(self):
        app_web.REGISTRY.clear()
        app_web.REGISTRY.update(self.old_reg)
        app_web._store = self.old_store
        app_web._rounds_cache.clear()

    def test_refresh_updates_rounds_cache(self):
        api = app_web.Api()
        r = api.refresh_contests(True)
        self.assertTrue(r["ok"], r)
        self.assertEqual(["k2"], [x["value"] for x in app_web._rounds_cache["fake_ct"]])

    def test_failed_discover_keeps_old_cache(self):
        class Broken(FakeContest):
            def discover(self):
                return {"ok": False, "rounds": [], "current": "", "filled": {},
                        "detail": "máº¡ng lá»—i"}

        app_web.REGISTRY["fake_ct"] = Broken
        api = app_web.Api()
        r = api.refresh_contests(True)
        # discover hong het => ok False + msg (truoc day ok:True xanh tren card chet)
        self.assertFalse(r["ok"], r)
        self.assertEqual(0, r["refreshed"])
        self.assertIn("0/1", r.get("msg", ""))
        self.assertEqual(["k1"], [x["value"] for x in app_web._rounds_cache["fake_ct"]])


class RefreshSinglePassTests(unittest.TestCase):
    """Mot lan bam "Lam moi" = MOT luot discover, khong goi lai status.

    Truoc day refresh_contests() xoa cache roi goi contests_status(force=True):
    moi click dang nhap BHTG lan thu 2 (throttle ~9 POST login/vai giay) va
    cong them 90s vao thoi gian cho. Lop test nay canh dung dieu do.
    """

    def setUp(self):
        self.old_reg = dict(app_web.REGISTRY)
        self.old_store = app_web._store
        app_web.REGISTRY.clear()
        app_web.REGISTRY["fake_ct"] = FakeContest
        app_web._store = MemoryStore()
        app_web._rounds_cache.clear()

    def tearDown(self):
        app_web.REGISTRY.clear()
        app_web.REGISTRY.update(self.old_reg)
        app_web._store = self.old_store
        app_web._rounds_cache.clear()
        app_web._status_cache.clear()

    def test_refresh_does_not_run_a_second_status_pass(self):
        api = app_web.Api()

        def boom(*a, **k):
            raise AssertionError("refresh_contests goi lai contests_status")

        api.contests_status = boom
        r = api.refresh_contests(True)
        self.assertTrue(r["ok"], r)
        self.assertEqual("active", r["statuses"]["fake_ct"]["state"])


class TlsAndAclTests(unittest.TestCase):
    """TLS pháº£i Báº¬T xÃ¡c minh chá»©ng thÆ°; má»i file data/ pháº£i khoÃ¡ quyá»n Ä‘á»c.

    TrÆ°á»›c Ä‘Ã¢y store.py táº¯t `check_hostname` + `CERT_NONE` á»Ÿ cáº£ 3 chá»— â‡’ MITM
    Ä‘Æ°á»£c phÃ©p trÃªn toÃ n bá»™ traffic (ká»ƒ cáº£ API key AI). VÃ  ACL chá»‰ khoÃ¡
    accounts/config/proxies, cÃ²n answers.json + contests.json káº¿ thá»«a quyá»n.
    """

    def test_no_disabled_certificate_verification_anywhere(self):
        import core.store as store
        src = (ROOT / "core" / "store.py").read_text(encoding="utf-8")
        self.assertNotIn("CERT_NONE", src)
        self.assertNotIn("check_hostname = False", src)

    def test_session_uses_verifying_https_handler(self):
        import core.store as store
        s = store.Session()
        handlers = s.op.handlers
        https = [h for h in handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertTrue(https, "khÃ´ng cÃ³ HTTPSHandler")
        ctx = https[0]._context
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ssl.CERT_REQUIRED, ctx.verify_mode)

    def test_every_data_file_is_locked(self):
        import core.store as store
        with tempfile.TemporaryDirectory() as td:
            old_dir, old_dir_var = store.DATA_DIR, store.DATA_DIR
            store.DATA_DIR = Path(td)
            try:
                p = Path(td) / "answers.json"
                p.write_text("{}", encoding="utf-8")
                store._restrict(p)
                if os.name == "nt":
                    out = subprocess.run(["icacls", str(p)], capture_output=True,
                                         text=True).stdout
                    self.assertNotIn("(I)", out, out)
                else:
                    self.assertEqual(0o600, p.stat().st_mode & 0o777)
            finally:
                store.DATA_DIR = old_dir_var



class CoreHardeningTests(unittest.TestCase):
    """CÃ¡c Ä‘Æ°á»ng há»ng mÃ  báº£n cÅ© nÃ©m exception ra ngoÃ i Api / lÃ m máº¥t dá»¯ liá»‡u.

    Má»—i test á»©ng vá»›i 1 fix trong core/store.py, core/auto.py, core/custom.py.
    ToÃ n bá»™ cháº¡y trong %TEMP% â€” khÃ´ng Ä‘á»¥ng data/ tháº­t.
    """

    def setUp(self):
        import core.auto as auto
        import core.custom as custom
        import core.store as store
        self.store, self.auto, self.custom = store, auto, custom
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        self._old = (auto.BANK_FILE, custom.FILE, custom.BAK)
        auto.BANK_FILE = self.dir / "answers.json"
        custom.FILE = self.dir / "contests.json"
        custom.BAK = self.dir / "contests.json.bak"
        self.addCleanup(self._restore)

    def _restore(self):
        self.auto.BANK_FILE, self.custom.FILE, self.custom.BAK = self._old

    # ---- store: proxy
    def test_bad_proxy_port_does_not_raise(self):
        for p in ("http://1.2.3.4:99999", "socks5://1.2.3.4:99999", "http://h:abc"):
            s = self.store.Session(p)
            self.assertTrue(s.proxy_err, p)
            self.assertEqual(0, s.request("GET", "https://example.test")[0])

    def test_ipv6_proxy_line_keeps_brackets(self):
        self.assertEqual("http://[::1]:8080", self.store.parse_proxy_line("[::1]:8080"))
        self.assertEqual("http://u:p@[::1]:8080",
                         self.store.parse_proxy_line("u:p@[::1]:8080"))
        self.assertEqual("", self.store.parse_proxy_line("http://"))   # khÃ´ng cÃ³ host

    def test_proxy_pool_tolerates_wrong_field_types(self):
        f = self.dir / "proxies.json"
        f.write_text(json.dumps([{"url": "http://a:1", "usedBy": "oops",
                                 "checkedAt": "yesterday"}, "junk"]), encoding="utf-8")
        old = self.store.PROXY_FILE
        self.store.PROXY_FILE = f
        try:
            p = self.store.ProxyPool()
            self.assertEqual(1, len(p.items))
            self.assertEqual(0, p.items[0]["checkedAt"])
            self.assertTrue(p.pick())                 # trÆ°á»›c Ä‘Ã¢y TypeError
            p.sync_usage([{"id": "a", "proxy": 123}])
        finally:
            self.store.PROXY_FILE = old

    # ---- store: ghi/Ä‘á»c file
    def test_failed_write_leaves_old_file_and_no_tmp(self):
        target = self.dir / "cfg.json"
        self.store._write_json(target, {"a": 1})
        before = target.read_text(encoding="utf-8")
        with self.assertRaises(TypeError):
            self.store._write_json(target, {"a": object()})     # khÃ´ng serialize Ä‘Æ°á»£c
        self.assertEqual(before, target.read_text(encoding="utf-8"))
        self.assertFalse((self.dir / "cfg.json.tmp").exists())

    def test_merge_keeps_default_when_user_sets_wrong_type(self):
        out = self.store.Store._merge({"provider": {"api_key": ""}}, {"provider": []})
        self.assertIsInstance(out["provider"], dict)

    def test_invalid_utf8_json_is_quarantined(self):
        f = self.dir / "bad.json"
        f.write_bytes(b'{"a": \xff\xfe broken')
        self.assertEqual("FB", self.store._read_json(f, "FB"))
        self.assertFalse(f.exists())
        self.assertTrue((self.dir / "bad.json.corrupt").exists())

    # ---- store: AI
    def test_extract_content_survives_wrong_shapes(self):
        for raw in ('{"choices":{"0":{"message":{"content":"X"}}}}',
                    '{"choices":[{"message":{"content":["a","b"]}}]}',
                    '{"choices":[1,2]}', 'null', '[]', '{"choices":[]}'):
            self.assertIsInstance(self.store._extract_content(raw), str)
        self.assertEqual("hi", self.store._extract_content(
            'data: {"choices":[{"delta":{"content":"hi"}}]}'))

    def test_provider_not_dict_reports_config_error(self):
        for bad in ([], None, 0):
            r = self.store.ai_complete("p", "s", {"provider": bad})
            self.assertTrue(r.startswith("ERR"), r)
            self.assertIn("provider", r)
            self.assertFalse(self.store.ai_models({"provider": bad})["ok"])

    def test_ai_models_rejects_non_list_data(self):
        import io
        for body in ({"data": None}, {"data": {"a": 1}}, {}):
            with patch.object(urllib.request, "urlopen",
                              return_value=io.BytesIO(json.dumps(body).encode())):
                r = self.store.ai_models({"provider": {"base_url": "http://x"}})
            self.assertFalse(r["ok"], body)

    # ---- auto: kho Ä‘Ã¡p Ã¡n
    def test_bank_survives_unreadable_and_wrong_shape(self):
        self.auto.BANK_FILE.write_bytes(b"\xff\xfe not utf8")
        self.assertEqual(0, self.auto.bank_size())        # trÆ°á»›c Ä‘Ã¢y UnicodeDecodeError
        self.assertTrue((self.dir / "answers.corrupt.json").exists())
        self.auto.BANK_FILE.write_text(json.dumps({"h": "string-not-dict"}), encoding="utf-8")
        self.assertEqual("", self.auto.bank_get("h", "qdnd"))   # trÆ°á»›c Ä‘Ã¢y AttributeError
        self.auto.bank_put("h", "a", "qdnd")                    # ghi Ä‘Ã¨ báº£n rÃ¡c, khÃ´ng ná»•

    def test_qhash_and_solve_tolerate_junk_input(self):
        self.assertIsInstance(self.auto.qhash(123, ["A", "B"]), str)
        r = self.auto.solve("x", "x", [{"id": 1, "text": "q", "options": ["A", "B"]},
                                       "garbage"], {}, use_ai=False)
        self.assertEqual(0, r["stats"]["solved"])

    # ---- custom: rollback
    def test_restore_backup_refuses_corrupt_bak(self):
        good = [{"key": "k1", "name": "n", "url": "https://a.vn"}]
        self.custom.FILE.write_text(json.dumps(good), encoding="utf-8")
        self.custom.BAK.write_text("{ broken", encoding="utf-8")
        r = self.custom.restore_backup()
        self.assertFalse(r["ok"])
        self.assertEqual(good, json.loads(self.custom.FILE.read_text(encoding="utf-8")))

    def test_add_on_non_list_file_does_not_crash(self):
        self.custom.FILE.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
        r = self.custom.add("T", "https://b.vn/thi")
        self.assertTrue(r["ok"], r)
        items = json.loads(self.custom.FILE.read_text(encoding="utf-8"))
        self.assertEqual(1, len(items))

    # ---- store: boot không được ghi proxy file rỗng
    def test_empty_pool_save_does_not_create_file(self):
        old = self.store.PROXY_FILE
        self.store.PROXY_FILE = self.dir / "proxies.json"
        self.addCleanup(setattr, self.store, "PROXY_FILE", old)
        self.store.ProxyPool().save()          # pool rỗng + file chưa có
        self.assertFalse(self.store.PROXY_FILE.exists(),
                         "boot không được tạo proxies.json rỗng trong data/")
        # xoá hết proxy trên file ĐÃ có vẫn phải ghi được [] thật
        self.store.PROXY_FILE.write_text('[{"url": "http://a:1"}]', encoding="utf-8")
        p = self.store.ProxyPool()
        p.remove(p.items[0]["id"])
        self.assertEqual([], json.loads(self.store.PROXY_FILE.read_text(encoding="utf-8")))

    # ---- đường dẫn phải tính lúc DÙNG, không đóng băng lúc import
    def test_paths_follow_data_dir_at_use_time(self):
        """Chỉ đổi store.DATA_DIR (không đổi ACC_FILE/CFG_FILE/...) thì mọi
        thứ vẫn phải ghi vào thư mục mới. Đây là gốc của việc data/proxies.json
        thật bị tạo trong một session test."""
        import core.store as store
        import core.auto as auto
        import core.custom as custom
        old = (store.DATA_DIR, store.ACC_FILE, store.CFG_FILE,
               store.PROXY_FILE, auto.BANK_FILE, custom.FILE, custom.BAK)
        self.addCleanup(self._restore_paths, old)
        store.DATA_DIR = self.dir
        # KHÔNG đặt lại ACC_FILE/CFG_FILE/PROXY_FILE/BANK_FILE/FILE/BAK
        st = store.Store()
        st.accounts = [{"id": "a", "contest": "bhtg"}]
        st.save_accounts()
        st.save_cfg({"theme": "light"})
        store.ProxyPool().add_many("1.2.3.4:8080")
        auto.bank_put("h" * 16, "A")
        custom.add("T", "https://c.vn/thi")
        for name in ("accounts.json", "config.json", "proxies.json",
                     "answers.json", "contests.json"):
            self.assertTrue((self.dir / name).is_file(), f"{name} phải nằm trong DATA_DIR mới")
        self.assertNotEqual(store.DATA_DIR, old[0])

    def _restore_paths(self, old):
        import core.store as store
        import core.auto as auto
        import core.custom as custom
        (store.DATA_DIR, store.ACC_FILE, store.CFG_FILE,
         store.PROXY_FILE, auto.BANK_FILE, custom.FILE, custom.BAK) = old


class BridgeInputGuardTests(unittest.TestCase):
    """JS gửi sai kiểu vào Api ⇒ phải trả {ok:False,error}, không ném ra bridge.

    Lỗi thật trong app.log 11:38:08: TypeError unhashable type 'list' ở
    remove_contest, ValueError/TypeError ở save_account.
    """

    def setUp(self):
        import app_web as aw
        self.aw = aw
        self.api = aw.Api()

    def test_save_account_rejects_non_dict(self):
        for junk in ([], [1, 2], "x", 0, 1.5, None, True):
            r = self.api.save_account(junk)
            self.assertIsInstance(r, dict, junk)
            self.assertFalse(r["ok"], junk)
            self.assertTrue(r.get("error") or r.get("msg"), junk)

    def test_remove_contest_rejects_unhashable_key(self):
        for junk in ([], {}, ["a"], {"k": 1}, 0, None):
            r = self.api.remove_contest(junk)
            self.assertIsInstance(r, dict, junk)
            self.assertFalse(r["ok"], junk)
            self.assertIn("không hợp lệ", r.get("error", ""), junk)

    def test_contest_form_rejects_unhashable_key(self):
        for junk in ([], {}, ["a"]):
            r = self.api.contest_form(junk)
            self.assertIsInstance(r, dict, junk)
            self.assertFalse(r["ok"], junk)


    def test_assign_proxies_bulk_rejects_non_iterable(self):
        for junk in (1.5, True, 0, "x", {}, None):
            r = self.api.assign_proxies_bulk(junk)
            self.assertIsInstance(r, dict, junk)
            self.assertFalse(r["ok"], junk)

    def test_ai_write_rejects_non_str_prompt(self):
        for junk in (1.5, True, ["a"], {"a": 1}, None, 0):
            r = self.api.ai_write(junk)
            self.assertIsInstance(r, dict, junk)
            self.assertFalse(r["ok"], junk)


class ContestAdapterSilentFailureTests(unittest.TestCase):
    """Đường hỏng IM LẶNG của adapter (không ném exception, báo thành công sai).

    Mỗi test ứng với 1 fix trong core/contests.py. Không mạng, không data/.
    """

    class _Sess:
        """Session giả: trả đúng shape Session thật (code, url, body)."""

        def __init__(self, submit_code=200, submit_body=""):
            self.submit_code, self.submit_body = submit_code, submit_body
            self.puts, self.posts = [], []

        def request(self, method, url, body, ctype=None, referer=None, **kw):
            self.puts.append(json.loads(body))
            return 200, url, ""

        def post_json(self, url, obj, referer="", **kw):
            self.posts.append(url)
            return self.submit_code, url, self.submit_body

        def get(self, url, **kw):
            return 200, url, self.page

    def test_bhtg_submit_rejects_html_200(self):
        from core.contests import BHTG
        s = self._Sess(submit_body="<html>trang đăng nhập</html>")
        r = BHTG(s, {}).submit({"attemptId": "A1", "questions": []}, {})
        self.assertFalse(r["ok"], r)                       # HTTP 200 + HTML ≠ đã nộp
        self.assertTrue(r.get("partial"))
        self.assertIn("kiểm tra", r["msg"].lower())

    def test_bhtg_submit_needs_server_result(self):
        from core.contests import BHTG
        s = self._Sess(submit_body='{"correctCount":3,"questionCount":5,"durationMs":"1234"}')
        r = BHTG(s, {}).submit({"attemptId": "A1", "questions": []}, {})
        self.assertTrue(r["ok"], r)
        self.assertIn("3/5", r["msg"])
        self.assertIn("0.0s", r["msg"])                    # durationMs chuỗi không được nổ

    def test_bhtg_submit_uses_server_question_index(self):
        from core.contests import BHTG
        s = self._Sess(submit_body='{"questionCount":2}')
        attempt = {"attemptId": "A1", "questions": [
            {"index": 0, "options": [{"key": "A"}]},
            {"index": 7, "options": [{"key": "B"}]},        # câu 1 tải hụt → index lệch
        ]}
        BHTG(s, {}).submit(attempt, {"0": "A", "7": "B"})
        self.assertEqual([0, 7], [p["questionIndex"] for p in s.puts])   # không phải [0, 1]

    def test_bhtg_submit_refuses_short_paper(self):
        from core.contests import BHTG
        s = self._Sess(submit_body='{"questionCount":2}')
        r = BHTG(s, {}).submit({"attemptId": "A1", "missing": 3, "questions": []}, {})
        self.assertFalse(r["ok"], r)                       # nộp đề thiếu câu = mất điểm
        self.assertIn("3 câu", r["msg"])
        self.assertEqual([], s.posts)                       # chưa gửi gì lên server

    def test_rsc_escaped_and_literal_decode_to_same_text(self):
        """Cùng 1 câu, 2 kiểu payload Next (UTF-8 thật vs \\uXXXX) → cùng text.

        Bản cũ: nhánh latin1 ném UnicodeEncodeError trên ký tự > U+00FF, blob giữ
        nguyên dấu `\"` ⇒ không tìm thấy `"quizz":` ⇒ ATGT báo hỏng trang dù
        trang bình thường.
        """
        from core.auto import qhash
        from core.contests import _rsc_extract_quizz
        stem = "Xe con (E), xe mô tô (D). Ai được ưu tiên?"

        def page(t, escaped):
            body = "".join('\"%s\"' % c if c == '"'
                           else ("\\u%04x" % ord(c) if escaped and ord(c) > 127 else c)
                           for c in t)
            return ('self.__next_f.push([1,"0:{\\"quizz\\":{\\"questions\\":[{\\"id\\":1,'
                    '\\"type\\":\\"multiple-choice\\",\\"content\\":\\"' + body + '\\",'
                    '\\"options\\":[{\\"id\\":901,\\"text\\":\\"A\\"}]}]}}"])')

        lit = _rsc_extract_quizz(page(stem, False))
        esc = _rsc_extract_quizz(page(stem, True))
        self.assertIsNotNone(lit)
        self.assertIsNotNone(esc)
        a, b = lit["questions"][0], esc["questions"][0]
        self.assertEqual(stem, a["content"])                 # không mangle
        self.assertEqual(a["content"], b["content"])         # 2 kiểu = 1 text
        # kho đáp án khoá theo qhash(text): text đúng ⇒ hash ổn định
        self.assertEqual(qhash(stem, a["options"]), qhash(a["content"], a["options"]))


    def test_qdnd_question_text_still_hashable(self):
        """QDND: text đọc từ trang thật vẫn ra nguyên vẹn (kho cũ không mồ côi)."""
        from core.contests import QDND

        class _S:
            def get(self, url, **kw):
                if url.endswith("/lam-bai-thi.html"):
                    return 200, url, PAGE
                return 200, url, "<html>Thoát var mathisinh</html>"

            def post_raw(self, url, raw, **kw):
                return 200, url, '{"d":"0"}'

        PAGE = ("<html><body>"
                '<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="101" '
                'data-thutu="1" data-luachon="11">'
                '<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="101" '
                'data-thutu="1" data-luachon="12">'
                "<div>Câu 1: Nội dung câu một là gì?</div>"
                "<div>A. Đáp án A</div><div>B. Đáp án B</div>"
                '<input id="hdlanthi" value="1"><input id="hdmadethi" value="55">'
                "</body></html>")
        r = QDND(_S(), {"memberId": 7}).open_attempt()
        self.assertTrue(r["ok"], r)
        q = r["questions"][0]
        self.assertEqual("Nội dung câu một là gì?", q["text"])
        self.assertEqual(["Đáp án A", "Đáp án B"], [o["text"] for o in q["options"]])


    def test_bhtg_submit_rejects_submitted_false(self):
        """Server trả `{"submitted": false}` = CHƯA lưu; không được báo thành công."""
        from core.contests import BHTG
        for body in ('{"submitted": false,"correctCount": null,'
                     '"questionCount": null,"durationMs": 1000}',
                     '{"submitted": false}',
                     '{"correctCount": null,"questionCount": null}'):
            s = self._Sess(submit_body=body)
            r = BHTG(s, {}).submit({"attemptId": "A1", "questions": []}, {})
            self.assertFalse(r["ok"], (body, r))
            self.assertTrue(r.get("partial"), (body, r))
            self.assertNotIn("None/None", r["msg"], (body, r))

    def test_bhtg_submit_accepts_submitted_true_without_counts(self):
        """Chiều ngược lại: `{"submitted": true}` không có điểm vẫn là thành công."""
        from core.contests import BHTG
        s = self._Sess(submit_body='{"submitted": true}')
        r = BHTG(s, {}).submit({"attemptId": "A1", "questions": []}, {})
        self.assertTrue(r["ok"], r)
        self.assertNotIn("None/None", r["msg"], r)

    def test_bhtg_string_index_never_falls_back_to_position(self):
        """index dạng chuỗi "5" phải gửi 5, KHÔNG được rơi về vị trí list."""
        from core.contests import BHTG
        s = self._Sess(submit_body='{"questionCount":2}')
        attempt = {"attemptId": "A1", "questions": [
            {"index": "5", "options": [{"key": "A"}]},
            {"index": "9", "options": [{"key": "B"}]},
        ]}
        BHTG(s, {}).submit(attempt, {"5": "A", "9": "B"})
        self.assertEqual([5, 9], [p["questionIndex"] for p in s.puts])

    def test_bhtg_missing_index_refuses_to_submit(self):
        """index không phải số ⇒ TỪ CHỐI, không gửi đáp án cho câu khác."""
        from core.contests import BHTG
        s = self._Sess(submit_body='{"questionCount":1}')
        for bad in (None, "abc", 1.5, True, [1]):
            r = BHTG(s, {}).submit({"attemptId": "A1",
                                    "questions": [{"index": bad,
                                                   "options": [{"key": "A"}]}]}, {"0": "A"})
            self.assertFalse(r["ok"], (bad, r))
        self.assertEqual([], s.puts)                    # không PUT nào

    def test_bhtg_guest_with_500_authme_is_not_logged_in(self):
        """`/auth/me` chết + `/contest` trả HTML 200 ⇒ guest, KHÔNG phải đã login."""
        from core.contests import BHTG

        class _G:
            def get(self, url, **kw):
                if url.endswith("/api/bff/auth/me"):
                    return 404, url, ""
                return 200, url, "<html>đăng nhập</html>"

        self.assertFalse(BHTG(_G(), {})._logged_in())

        class _U:
            def get(self, url, **kw):
                if url.endswith("/api/bff/auth/me"):
                    return 404, url, ""
                return 200, url, '{"currentWeek":{"weekNo":3},"attemptsLeft":2}'

        self.assertTrue(BHTG(_U(), {})._logged_in())     # trang thật vẫn nhận

    def test_qdnd_one_missing_stem_blocks_open(self):
        """`any` là không đủ: 1 câu rỗng trong 2 câu vẫn phải dừng.

        Trước đây: `any(q["text"])` ⇒ mở đề ok với 1 câu rỗng, AI đoán mù, nộp
        xong báo "nộp thành công — 2 câu".
        """
        from core.contests import QDND

        class _S:
            def get(self, url, **kw):
                if url.endswith("/lam-bai-thi.html"):
                    return 200, url, PAGE
                return 200, url, "<html>Thoát var mathisinh</html>"

            def post_raw(self, url, raw, **kw):
                return 200, url, '{"d":"0"}'

        PAGE = ("<html><body>"
                # câu 1 có đề bài
                '<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="101" '
                'data-thutu="1" data-luachon="11">'
                '<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="101" '
                'data-thutu="1" data-luachon="12">'
                "<div>Câu 1: Đề bài đọc được?</div>"
                "<div>A. Đáp án A</div><div>B. Đáp án B</div>"
                # câu 2 KHÔNG có đề bài (chỉ có input)
                '<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="102" '
                'data-thutu="2" data-luachon="21">'
                '<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="102" '
                'data-thutu="2" data-luachon="22">'
                '<input id="hdlanthi" value="1"><input id="hdmadethi" value="55">'
                "</body></html>")
        r = QDND(_S(), {"memberId": 7}).open_attempt()
        self.assertFalse(r["ok"], r)
        self.assertIn("1/2", r["msg"] + "", r)


    def test_atgt_open_rejects_empty_paper(self):
        from core.contests import ATGT
        s = self._Sess()
        s.page = 'self.__next_f.push([1,"\\"quizz\\":{\\"questions\\":[1,2,3]}"])'
        r = ATGT(s, {}).open_attempt()
        self.assertFalse(r["ok"], r)                        # payload còn nhưng 0 câu đọc được
        self.assertIn("0 câu", r["msg"])


class AutoSolveLoopTests(unittest.TestCase):
    """Vòng sống còn của app: solve() -> learn() -> kho -> solve() lần sau.

    Test thẳng seam `core.auto` với DATA_DIR trong %TEMP%. KHÔNG `import app_web`:
    import nó dựng Store()/ProxyPool() trên data/ thật và ghi app.log thật.
    KHÔNG stub `store.ai_complete` — stub `auto._ai_answer` để test đúng tầng hỏi AI.
    """

    def setUp(self):
        from core import auto, store
        self.auto, self.store = auto, store
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._old_dir, self._old_bank = store.DATA_DIR, auto.BANK_FILE
        store.DATA_DIR = Path(self.tmp.name)
        # BANK_FILE == bản gốc => _bank_path() đi theo store.DATA_DIR (tại lúc dùng)
        auto.BANK_FILE = auto._ORIG_BANK
        self.addCleanup(self._restore)

    def _restore(self):
        self.store.DATA_DIR, self.auto.BANK_FILE = self._old_dir, self._old_bank

    QS = [
        {"id": 1, "text": "Câu một hỏi gì?", "options": [
            {"key": "A", "text": "Đáp án A1"}, {"key": "B", "text": "Đáp án B1"}]},
        {"id": 2, "text": "Câu hai hỏi gì?", "options": [
            {"key": "A", "text": "Đáp án A2"}, {"key": "B", "text": "Đáp án B2"}]},
        {"id": 3, "text": "Câu ba hỏi gì?", "options": [
            {"key": "A", "text": "Đáp án A3"}, {"key": "B", "text": "Đáp án B3"}]},
    ]

    def _qs(self, with_key=False, shuffle=False):
        import copy
        out = copy.deepcopy(self.QS)
        for q in out:
            if with_key:
                q["correctKey"] = "B"
            if shuffle:
                q["options"].reverse()          # qhash bỏ qua thứ tự phương án
        return out

    @staticmethod
    def _chosen_texts(r):
        """Nhãn chọn -> text phương án, để so được khi thứ tự A/B đã đảo."""
        qs = r["_qs"]
        picks = {}
        for q in qs:
            key = r["answers"].get(str(q["id"]))
            opt = next((o for o in q["options"] if o["key"] == key), None)
            picks[str(q["id"])] = opt["text"] if opt else ""
        return picks

    def test_ai_answers_are_NOT_learned(self):
        """AI đoán thì KHÔNG vào kho (kho chỉ nhận nguồn chắc chắn html/bank)."""
        qs = self._qs()
        with patch.object(self.auto, "_ai_answer", return_value="A"):
            r = self.auto.solve("bhtg", "BHTG", qs, {})
        self.assertEqual(3, r["stats"]["ai"], r["stats"])
        n = self.auto.learn(qs, r["answers"], "bhtg", r["sources"],
                            expected_keys=r["keys"])
        self.assertEqual(0, n)                       # học AI = đầu độc kho
        self.assertEqual(0, self.auto.bank_size())

    def test_html_learns_then_bank_reuses_with_AI_broken(self):
        """html -> kho (3 entry) -> lượt sau AI chết vẫn giải đủ, 0 lần gọi AI."""
        qs = self._qs(with_key=True)
        with patch.object(self.auto, "_ai_answer",
                          side_effect=AssertionError("không được gọi AI")):
            r1 = self.auto.solve("bhtg", "BHTG", qs, {})
        self.assertEqual(3, r1["stats"]["html"], r1["stats"])
        self.assertEqual(3, self.auto.learn(qs, r1["answers"], "bhtg", r1["sources"],
                                            expected_keys=r1["keys"]))
        self.assertEqual(3, self.auto.bank_size())   # 3, không 0 và không 6

        r1["_qs"] = qs
        want = self._chosen_texts(r1)

        qs2 = self._qs(shuffle=True)                 # đề đảo thứ tự phương án
        with patch.object(self.auto, "_ai_answer",
                          side_effect=RuntimeError("AI hỏng")):
            r2 = self.auto.solve("bhtg", "BHTG", qs2, {})
        self.assertEqual(3, r2["stats"]["bank"], r2["stats"])
        self.assertEqual(0, r2["stats"]["ai"])
        r2["_qs"] = qs2
        self.assertEqual(want, self._chosen_texts(r2))   # đúng phương án, không lệch

    def test_bank_does_not_leak_across_contests(self):
        """Cùng câu hỏi ở cuộc thi khác KHÔNG được dùng đáp án đã học."""
        qs = self._qs(with_key=True)
        with patch.object(self.auto, "_ai_answer", return_value=""):
            r1 = self.auto.solve("bhtg", "BHTG", qs, {})
        self.assertEqual(3, self.auto.learn(qs, r1["answers"], "bhtg", r1["sources"],
                                            expected_keys=r1["keys"]))
        with patch.object(self.auto, "_ai_answer", return_value=""):
            r2 = self.auto.solve("atgt", "ATGT", self._qs(with_key=False), {})
        self.assertEqual(0, r2["stats"]["bank"], r2["stats"])
        self.assertEqual(0, len(r2["answers"]))


class Round3LossGuardTests(unittest.TestCase):
    """Vong 3: cac duong lam MAT LUOT THI hoac bao nop thanh cong khi chua nop."""

    AT = {"attemptId": "A1", "questionCount": 1,
          "questions": [{"index": 0, "options": [{"key": "A"}]}]}

    def _bhtg(self, put_body):
        class _S:
            def __init__(self):
                self.puts, self.posts = [], []

            def request(self, m, u, b, *a, **k):
                self.puts.append(json.loads(b))
                return 200, u, put_body

            def post_json(self, u, o, **k):
                self.posts.append(u)
                return 200, u, '{"correctCount":1,"questionCount":1}'
        return _S()

    def test_put_200_with_error_is_not_a_saved_answer(self):
        """PUT 200 kem `error` (khong chi `message`) = cau KHONG duoc ghi."""
        from core.contests import BHTG
        for body in ('{"error":"bad"}', '{"message":"het gio"}'):
            s = self._bhtg(body)
            r = BHTG(s, {}).submit(self.AT, {"0": "A"})
            self.assertFalse(r["ok"], (body, r))
            self.assertEqual([], s.posts, "van nop sau khi cau bi tu choi: %s" % body)

    def test_put_empty_body_still_counts_as_saved(self):
        """Chieu nguoc: server that tra 204 rong - khong duoc chan."""
        from core.contests import BHTG
        for body in ("", "{}", '{"ok":true}'):
            s = self._bhtg(body)
            self.assertTrue(BHTG(s, {}).submit(self.AT, {"0": "A"})["ok"], body)

    def _qdnd(self):
        class _S:
            def __init__(self):
                self.posts = []

            def get(self, u, **k):
                return 200, u, "<html>Tho\u00e1t var mathisinh=7</html>"

            def post_raw(self, u, raw, **k):
                self.posts.append((u, raw))
                return 200, u, '{"d":{"Submitted":true}}'
        return _S()

    QS = [{"thutu": i, "macauhoi": str(100 + i),
           "options": [{"key": "A", "id": str(i * 10 + 1)},
                       {"key": "B", "id": str(i * 10 + 2)}]} for i in (1, 2, 3)]
    ATT = {"madethi": "55", "lanthi": "1", "questions": QS}

    def test_qdnd_unmapped_answer_refuses_instead_of_sending_short(self):
        """3 cau tra loi, 1 cau chon chu khong co trong options => 0 POST."""
        from core.contests import QDND
        s = self._qdnd()
        r = QDND(s, {"memberId": 7}).submit(self.ATT, {"1": "A", "2": "C", "3": "B"})
        self.assertFalse(r["ok"], r)
        self.assertEqual([], s.posts, "nop 2/3 cau => mat luot")

    def test_qdnd_full_and_empty_papers(self):
        from core.contests import QDND
        s = self._qdnd()
        r = QDND(s, {"memberId": 7}).submit(self.ATT, {"1": "A", "2": "B", "3": "B"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(1, len(s.posts))
        s = self._qdnd()
        r = QDND(s, {"memberId": 7}).submit(self.ATT, {})
        self.assertFalse(r["ok"], r)                  # khong nop bai trang
        self.assertEqual([], s.posts)

    def test_qdnd_non_string_essay_does_not_raise(self):
        """JS gui essay = 1.5/True/list => `.strip()` nem sau khi da dien xong."""
        from core.contests import QDND
        for bad in (1.5, True, ["x"], {"a": 1}):
            s = self._qdnd()
            r = QDND(s, {"memberId": 7}).submit(
                self.ATT, {"1": "A", "2": "B", "3": "B", "essay": bad})
            self.assertTrue(r["ok"], (bad, r))

    def test_qdnd_unknown_attempts_left_does_not_post_kick(self):
        """`_left()` khong doc duoc (500 / HTML / d="2") => KHONG POST mo de."""
        from core.contests import QDND
        for body, code in (('{"d":"1"}', 200), ('{"d":"2"}', 200),
                           ("<html>boom", 500), ("not json", 200)):
            class _S:
                posts = []

                def get(self, u, **k):
                    return 200, u, ("<html>Tho\u00e1t var mathisinh=7</html>"
                                    if u.endswith("/vao-thi.html") else "<html></html>")

                def post_raw(self, u, raw, **k):
                    self.posts.append(u)
                    if u.endswith("kiemtraduocphepthitracnghiem"):
                        return code, u, body
                    return 200, u, '{"d":""}'
            s = _S()
            r = QDND(s, {"memberId": 7}).open_attempt()
            kicks = [u for u in s.posts if "updatethoigian" in u]
            self.assertFalse(r["ok"], (body, code, r))
            self.assertEqual([], kicks, "van POST mo de khi khong biet luot: %s" % body)

    def test_qdnd_known_left_still_opens(self):
        """Chieu nguoc: `d="0"` (con luot) van mo de - chan khong duoc qua tay."""
        from core.contests import QDND

        class _S:
            posts = []

            def get(self, u, **k):
                return 200, u, ("<html>Tho\u00e1t var mathisinh=7</html>"
                                if u.endswith("/vao-thi.html") else "<html></html>")

            def post_raw(self, u, raw, **k):
                self.posts.append(u)
                if "kiemtraduocphep" in u:
                    return 200, u, '{"d":"0"}'
                return 200, u, '{"d":""}'
        s = _S()
        QDND(s, {"memberId": 7}).open_attempt()
        self.assertEqual(1, len([u for u in s.posts if "updatethoigian" in u]))

    def test_atgt_proof_must_cover_every_answer(self):
        """Echo 6/8 ma bao "nop thanh cong" = nop thieu ma tuong xong."""
        from core.contests import ATGT

        def run(echo_n, n_ans):
            class _S:
                def get(self, u, **k):
                    if "/_next/static/" in u:
                        return 200, u, 'x("' + "a" * 40 + '",o1.callServer,"postQuizzResult")'
                    return 200, u, '<html><script src="/_next/static/x.js"></script></html>'

                def request(self, m, u, b, *a, **k):
                    ans = json.loads(b)[1]["answers"]
                    qids = sorted(ans, key=int)[:echo_n]
                    return 200, u, ('1:{"answers":{' + ",".join(
                        '"%s":{"id":"%s"}' % (q, ans[q]["id"]) for q in qids) + '}}')
            c = ATGT(_S(), {"fullName": "A", "phone": "1", "cccd": "2", "unit": "U"})
            ans = {str(i): {"id": "o%d" % i, "text": ""} for i in range(n_ans)}
            return c.submit({"slug": "s"}, {"answers": ans})

        self.assertFalse(run(6, 8)["ok"])       # thieu 2 cau => khong duoc bao xong
        self.assertTrue(run(8, 8)["ok"])
        self.assertTrue(run(5, 5)["ok"])        # de that 5 cau van chay


class AtgtSubmitShapeTests(unittest.TestCase):
    """ATGT: field tai khoan / essay do JS gui sai kieu khong duoc nem giua luc nop."""

    class _S:
        def __init__(self):
            self.posts = []

        def get(self, u, **k):
            if "/_next/static/" in u:
                return 200, u, 'x("' + "a" * 40 + '",o1.callServer,"postQuizzResult")'
            return 200, u, '<html><script src="/_next/static/x.js"></script></html>'

        def request(self, m, u, b, *a, **k):
            self.posts.append(json.loads(b))
            return 200, u, '1:{"answers":{"1":{"id":"o1"}}}'

    def _submit(self, acc, answers):
        from core.contests import ATGT
        s = self._S()
        return ATGT(s, acc).submit({"slug": "s"}, answers), s

    def test_non_string_account_fields_do_not_raise(self):
        """config.json sua tay: fullName = 123 / [..] ⇒ `.strip()` nem truoc khi nop."""
        r, s = self._submit({"fullName": 123, "phone": 900, "cccd": 1.5,
                             "unit": ["x"], "email": {"a": 1}},
                            {"answers": {"1": {"id": "o1"}}})
        self.assertTrue(r["ok"], r)
        body = s.posts[0][1]
        self.assertEqual("123", body["fullName"])
        self.assertEqual("900", body["phoneNumber"])
        self.assertEqual("1.5", body["identityNumber"])
        self.assertEqual("Sơn La", body["unitWorking"])   # list ⇒ rỗng ⇒ mặc định

    def test_non_string_essay_does_not_raise(self):
        for bad in (1.5, True, ["x"], {"a": 1}):
            r, s = self._submit({"fullName": "A", "phone": "1", "cccd": "2"},
                                {"answers": {"1": {"id": "o1"}}, "essay": bad})
            self.assertTrue(r["ok"], (bad, r))
            self.assertNotIn("essay", s.posts[0][1]["answers"], bad)

    def test_string_essay_still_sent(self):
        r, s = self._submit({"fullName": "A", "phone": "1", "cccd": "2"},
                            {"answers": {"1": {"id": "o1"}}, "essay": "  bai giai  "})
        self.assertTrue(r["ok"], r)
        self.assertEqual({"text": "  bai giai  "}, s.posts[0][1]["answers"]["essay"])


class DiscoverNoopFlagTests(unittest.TestCase):
    """Cuoc thi khong co adapter KHONG duoc tinh la "lam moi thanh cong".

    `BaseContest.discover()` doc 0 trang nao, tra ok=True - vo hai voi
    contest_form, nhung `refresh_contests` dem ok_n tu do ⇒ 1 cuoc thi tu them
    lam toast xanh trong khi moi adapter that deu chet.
    """

    def test_plain_base_contest_discover_is_flagged_noop(self):
        from core.contests import BaseContest
        from core.store import Session
        r = BaseContest(Session(""), {}).discover()
        self.assertTrue(r["noop"], r)

    def test_added_contest_discover_is_flagged_noop(self):
        from core.contests import AddedContest
        from core.store import Session
        r = AddedContest(Session(""), {"key": "x", "name": "X",
                                       "url": "http://127.0.0.1:1"}).discover()
        self.assertTrue(r["noop"], r)

    def test_real_adapters_are_not_flagged_noop(self):
        """Nguoc lai: adapter that KHONG duoc mang co ⇒ khong bi bo khoi ok_n."""
        from core.contests import BHTG, QDND, ATGT
        from core.store import Session

        class _S:
            def get(self, *a, **k):
                return 200, "", '{"currentWeek": {"weekNo": 42}}'

            def post_json(self, *a, **k):
                return 200, "", '{"user": {"id": 1}}'

        for cls in (BHTG, QDND, ATGT):
            r = cls(_S(), {"phone": "1", "password": "2"}).discover()
            self.assertNotIn("noop", r, (cls.__name__, r))


class BudgetExpiryMessageTests(unittest.TestCase):
    """Het ngan sach 25s KHONG duoc bao la "mat mang".

    `Session.request` tra `(0, url, "ERR het thoi gian cho …")` khi `deadline`
    het. `_srv_msg` cu bo body di va dich ma 0 thanh "khong ket noi duoc toi
    trang thi (mang/proxy/timeout)" ⇒ user tuong mat mang, bam lai lien tuc,
    trong khi ly do that la app tu bo cuoc vi trang qua tai.
    """

    def test_err_body_from_session_is_surfaced_verbatim(self):
        from core.contests import _srv_msg
        m = _srv_msg(0, "ERR hết thời gian chờ trang thi (quá tải) — thử lại sau")
        self.assertIn("hết thời gian chờ", m)
        self.assertNotIn("không kết nối được", m)

    def test_raw_timeout_error_body_is_translated_to_vietnamese(self):
        """Body "ERR TimeoutError: timed out" ⇒ câu tiếng Việt, không lộ lỗi thô."""
        from core.contests import _srv_msg
        m = _srv_msg(0, "ERR TimeoutError: timed out")
        self.assertIn("thời gian chờ trang thi", m)
        self.assertNotIn("timed out", m)
        self.assertNotIn("không kết nối được", m)

    def test_real_connectivity_failure_still_says_network(self):
        """Nguoc lai: body rong (DNS/refused that) VAN phai bao loi mang."""
        from core.contests import _srv_msg
        self.assertIn("không kết nối được", _srv_msg(0, ""))

    def test_server_json_message_still_wins(self):
        from core.contests import _srv_msg
        m = _srv_msg(401, '{"message":"Phiên đăng nhập đã hết hạn."}')
        self.assertEqual(m, "Phiên đăng nhập đã hết hạn.")


class NumericEndsAtTests(unittest.TestCase):
    """`currentWeek.endsAt` là epoch SỐ ⇒ `deadline` KHÔNG được là int.

    `app_web.refresh_contests` sort `statuses[k].get("deadline") or "9999"` ⇒
    so số với chuỗi ⇒ TypeError ⇒ CẢ lần làm mới chết, không chỉ 1 cuộc thi.
    Hợp đồng: `deadline` LUÔN là chuỗi (ISO) hoặc rỗng.
    """

    def _bhtg(self, body):
        from core.contests import BHTG
        from core import store

        class _S:
            def get(self, url, referer=None, timeout=30):
                return 200, url, body
            def post_json(self, *a, **k):
                return 200, "", "{}"

        c = BHTG(_S(), {"phone": "0900", "password": "pw"})
        return c

    def test_discover_deadline_is_always_string(self):
        c = self._bhtg('{"currentWeek": {"weekNo": 4, "endsAt": 1799999999}}')
        r = c.discover()
        for rd in (r.get("rounds") or []):
            self.assertIsInstance(rd.get("deadline"), str, rd)
            self.assertIsInstance(rd.get("deadline_text"), str, rd)

    def test_status_deadline_is_always_string(self):
        c = self._bhtg('{"currentWeek": {"weekNo": 4, "endsAt": 1799999999}}')
        r = c.status()
        self.assertIsInstance(r.get("deadline"), str, r)


class ActionIdScanCapTests(unittest.TestCase):
    """`ATGT._action_id` dò tối đa 24 chunk JS, mỗi chunk timeout=25.

    Site treo giữa chừng ⇒ 24 × 25s = 600s không phản hồi (đo được 25.0s/chunk
    với tar-pit). Phải có TRẦN cho cả lượt dò.
    """

    def test_chunk_scan_timeouts_are_bounded(self):
        """Mỗi chunk treo hết timeout ⇒ lượt dò phải DỪNG, không quét 24 chunk."""
        import time as _t
        from core.contests import ATGT

        clock = {"now": 1000.0}

        class _S:
            def __init__(self):
                self.timeouts = []

            def get(self, url, referer=None, timeout=30):
                self.timeouts.append(timeout)
                clock["now"] += timeout      # coi như request treo hết timeout
                return 0, url, "ERR TimeoutError: timed out"

        real = _t.monotonic
        _t.monotonic = lambda: clock["now"]
        try:
            s = _S()
            a = ATGT(s, {})
            a.origin = "http://x"
            a._slug_hint = "s"
            page = "".join(f'<script src="/_next/static/c{i}.js"></script>'
                           for i in range(24))
            a._action_id(page)
        finally:
            _t.monotonic = real
        # trần 45s cho CẢ lượt dò ⇒ không quét được 24 chunk treo (24 × 25s).
        self.assertLessEqual(sum(s.timeouts), 45,
                             "tổng timeout dò chunk vượt trần: %r" % (s.timeouts,))
        self.assertLess(len(s.timeouts), 24,
                        "phải dừng sớm, không quét hết 24 chunk: %r" % (s.timeouts,))


    def test_submit_reports_network_failure_not_markup_change(self):
        """Site chết / mạng chết ⇒ KHÔNG được đổ lỗi "trang đổi giao diện".

        Trước: `self.s.get(url)` bỏ qua mã HTTP ⇒ lỗi mạng đi tiếp và cuối cùng
        báo "trang đổi giao diện" ⇒ user đi sửa code thay vì hiểu là trang
        không phản hồi.
        """
        from core.contests import ATGT

        class _S:
            def get(self, url, referer=None, timeout=30):
                return 0, url, "ERR TimeoutError: timed out"

        a = ATGT(_S(), {"fullName": "A", "phone": "09", "cccd": "01"})
        a.origin = "http://x"
        r = a.submit({"slug": "s"}, {"answers": {"q1": {"id": "x", "text": "y"}}})
        self.assertFalse(r.get("ok"), r)
        self.assertIn("không kết nối được", r.get("msg", ""), r)
        self.assertNotIn("đổi giao diện", r.get("msg", ""), r)


class SubmitPartialTests(unittest.TestCase):
    """Nộp bài hỏng GIỮA CHỪNG ⇒ phải báo `partial` (user còn ở màn thi).

    Không có `partial` ⇒ UI coi là lỗi thường ⇒ user bấm "Nộp" lại ⇒ nộp 2
    lần ⇒ mất lượt thi thật. Mã 0 (mất mạng/proxy) KHÔNG phải HTTP ⇒ không
    được ghi "HTTP 0"; body thô ("ERR TimeoutError") không được lộ ra UI.
    """

    class _S:
        """Session giả: PUT câu trả code tuỳ, POST nộp trả code tuỳ."""

        def __init__(self, put_code=204, post_code=200, post_body="boom"):
            self.put_code, self.post_code, self.post_body = put_code, post_code, post_body
            self.puts, self.posts = [], []

        def request(self, method, url, body, ctype=None, referer=None, **kw):
            self.puts.append(json.loads(body))
            return self.put_code, url, "boom"

        def post_json(self, url, obj, referer="", **kw):
            self.posts.append(url)
            return self.post_code, url, self.post_body

        def get(self, url, **kw):
            return 200, url, ""

    def _attempt(self):
        return {"attemptId": "A1", "questionCount": 2, "questions": [
            {"index": 0, "options": [{"key": "A"}]},
            {"index": 1, "options": [{"key": "B"}]}]}

    def test_put_failure_is_partial(self):
        from core.contests import BHTG
        s = self._S(put_code=500)
        r = BHTG(s, {}).submit(self._attempt(), {"0": "A", "1": "B"})
        self.assertFalse(r.get("ok"), r)
        self.assertTrue(r.get("partial"), r)

    def test_submit_post_failure_is_partial(self):
        from core.contests import BHTG
        s = self._S(post_code=500)
        r = BHTG(s, {}).submit(self._attempt(), {"0": "A", "1": "B"})
        self.assertFalse(r.get("ok"), r)
        self.assertTrue(r.get("partial"), r)

    def test_network_failure_message_is_translated(self):
        """code 0 + body "ERR TimeoutError: timed out" ⇒ tiếng Việt, không lộ thô."""
        from core.contests import _fail_msg
        m = _fail_msg("nộp", 0, "ERR TimeoutError: timed out")
        self.assertNotIn("TimeoutError", m)
        self.assertNotIn("HTTP 0", m)
        self.assertIn("thời gian chờ", m)

    def test_bhtg_question_count_confirms_hidden_score(self):
        from core.contests import BHTG
        body = json.dumps({"correctCount": None, "questionCount": 2})
        r = BHTG(self._S(post_body=body), {}).submit(
            self._attempt(), {"0": "A", "1": "B"})
        self.assertTrue(r.get("ok"), r)
        self.assertIn("nộp thành công", r.get("msg", ""))


class AtgtTypeRenameTests(unittest.TestCase):
    """Server ATGT đổi tên `type` ⇒ MC rơi vào `essays` ⇒ mất câu khi nộp.

    Câu MC bị xếp vào essays thì không có `id` ⇒ bị lọc khỏi bằng chứng nộp
    ⇒ server KHÔNG ghi câu đó mà app vẫn báo "nộp thành công".
    """

    def _open(self, qtype):
        from core.contests import ATGT
        body = ('self.__next_f.push([1,"\\"quizz\\":{\\"questions\\":[{\\"id\\":7,'
                '\\"type\\":\\"%s\\",\\"title\\":\\"Cau 1\\",\\"content\\":\\" noi dung \\",'
                '\\"options\\":[{\\"id\\":91,\\"text\\":\\"A\\"}]}]}}"])') % qtype
        s = self._S(body)
        return ATGT(s, {}).open_attempt()

    class _S:
        def __init__(self, page):
            self.page = page

        def get(self, url, referer=None, timeout=30):
            return 200, url, self.page

    def test_multiple_choice_under_new_names_stays_mc(self):
        for t in ("multiple-choice", "multiple_choice", "multipleChoice",
                  "MULTIPLE-CHOICE"):
            r = self._open(t)
            self.assertTrue(r.get("ok"), (t, r))
            self.assertEqual(1, len(r.get("multipleChoice") or []), t)
            self.assertEqual(0, len(r.get("essays") or []), t)

    def test_essay_question_with_no_options_stays_essay(self):
        from core.contests import ATGT
        body = ('self.__next_f.push([1,"\\"quizz\\":{\\"questions\\":[{\\"id\\":7,'
                '\\"type\\":\\"essay\\",\\"title\\":\\"Tu luan\\",\\"content\\":\\"\\"}]}}"])')
        r = ATGT(self._S(body), {}).open_attempt()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(0, len(r.get("multipleChoice") or []), r)
        self.assertEqual(1, len(r.get("essays") or []), r)


class QdndLostQuestionTests(unittest.TestCase):
    """Câu QDND có `data-macauhoi` KHÔNG phải số ⇒ rớt khỏi `questions`.

    Không đếm ⇒ `missing=None` ⇒ `submit` không chặn ⇒ nộp 9/10 câu mà vẫn
    báo "nộp thành công" (QĐND chỉ 2 lượt/kỳ ⇒ mất điểm im lặng).
    """

    @staticmethod
    def _page(n=10, bad_index=None):
        qids = [str(101 + i) for i in range(n)]
        if bad_index is not None:
            qids[bad_index] = "abc"
        opt = "".join('<input class="uk-radio hpc-cauhoitracnghiem" data-macauhoi="%s" '
                      'data-thutu="%d" data-luachon="%d">'
                      % (q, i + 1, 10 * i + j)
                      for i, q in enumerate(qids) for j in (1, 2))
        body = "".join("<div>Câu %d: Nội dung câu %d</div><div>A. A</div><div>B. B</div>"
                       % (i + 1, i + 1) for i in range(n))
        return ('<html><body>' + body + opt +
                '<input id="hdlanthi" value="1"><input id="hdmadethi" value="55">'
                '</body></html>')

    class _S:
        def __init__(self, page):
            self.page = page
            self.posts = []

        def get(self, url, **kw):
            if url.endswith("/lam-bai-thi.html"):
                return 200, url, self.page
            return 200, url, "<html>Thoát var mathisinh=7</html>"

        def post_raw(self, url, raw, **kw):
            self.posts.append(url)
            if url.endswith("SubmitExam"):
                return 200, url, json.dumps({"d": {"Submitted": True, "AttemptNo": 1}})
            return 200, url, '{"d":"0"}'      # kiemtraduocphep ⇒ "còn lượt thi"

    def test_all_questions_read_when_ids_are_numeric(self):
        from core.contests import QDND
        r = QDND(self._S(self._page(10)), {"memberId": 7}).open_attempt()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(10, len(r.get("questions") or []), r)
        self.assertEqual(10, r.get("questionCount"), r)
        self.assertEqual(0, r.get("missing"), r)

    def test_question_without_any_macauhoi_is_counted(self):
        """Câu 3 thiếu HẲN `data-macauhoi` (chỉ có `data-thutu`) từng lọt:
        `questionCount=9 missing=0` ⇒ nộp 9 câu, báo "nộp thành công — 9 câu"."""
        page = self._page(10).replace('data-macauhoi="103" ', '')
        self.assertNotIn('data-macauhoi="103"', page)
        from core.contests import QDND
        s = self._S(page)
        r = QDND(s, {"memberId": 7}).open_attempt()
        self.assertEqual(10, r.get("questionCount"), r)
        self.assertEqual(1, r.get("missing"), r)
        sub = QDND(s, {"memberId": 7}).submit(r, {str(q["thutu"]): "A" for q in r["questions"]})
        self.assertFalse(sub.get("ok"), sub)
        self.assertEqual([], [u for u in s.posts if u.endswith("SubmitExam")])

    def test_lost_question_is_counted_and_blocks_submit(self):
        from core.contests import QDND
        s = self._S(self._page(10, bad_index=2))
        r = QDND(s, {"memberId": 7}).open_attempt()
        self.assertEqual(9, len(r.get("questions") or []), r)
        self.assertEqual(10, r.get("questionCount"), r)
        self.assertEqual(1, r.get("missing"), r)
        ans = {str(q["thutu"]): "A" for q in r["questions"]}
        sub = QDND(s, {"memberId": 7}).submit(r, ans)
        self.assertFalse(sub.get("ok"), sub)
        self.assertEqual([], [u for u in s.posts if u.endswith("SubmitExam")],
                         "phải chặn TRƯỚC khi POST bài")


if __name__ == "__main__":
    unittest.main(verbosity=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)


# ---- core: proxy lines rác + mask mật khẩu + kho đáp án bị khoá (bug #233)
class CoreProxyAndBankTests(unittest.TestCase):
    def test_junk_proxy_lines_rejected(self):
        """Dòng rác từng bị nuốt thành URL proxy ⇒ lọt vào kho ⇒ gán cho tài
        khoản ⇒ mọi request trả 'ERR cấu hình proxy'."""
        bad = [
            "socks9://1.2.3.4:1080",        # scheme lạ
            "ftp://1.2.3.4:21",
            "file:///etc/passwd",
            "1.2.3.4:8080,5.6.7.8:9090",    # 2 proxy 1 dòng (dấu phẩy)
            "1.2.3.4:8080 5.6.7.8:9090",    # 2 proxy 1 dòng (khoảng trắng)
            "http://",                      # không host
            "http://h",                     # không cổng
        ]
        for line in bad:
            with self.subTest(line=line):
                self.assertEqual("", parse_proxy_line(line))

    def test_documented_proxy_forms_still_parse(self):
        cases = {
            "1.2.3.4:8080": "http://1.2.3.4:8080",
            "user:pass@1.2.3.4:8080": "http://user:pass@1.2.3.4:8080",
            "1.2.3.4:8080:user:pass": "http://user:pass@1.2.3.4:8080",
            "user:pass:1.2.3.4:8080": "http://user:pass@1.2.3.4:8080",
            "127.0.0.1:8080 user:real_password":
                "http://user:real_password@127.0.0.1:8080",
            "socks5://1.2.3.4:1080": "socks5://1.2.3.4:1080",
            "u:p@[::1]:8080": "http://u:p@[::1]:8080",
        }
        for line, want in cases.items():
            with self.subTest(line=line):
                self.assertEqual(want, parse_proxy_line(line))

    def test_mask_hides_password_with_extra_at_sign(self):
        """`http://u@:pw@h:8080`: regex cũ không match ⇒ mật khẩu ra UI/log."""
        from core.store import _mask
        self.assertEqual("http://user:***@h:1", _mask("http://user:pass@h:1"))
        self.assertNotIn("pw", _mask("http://u@:pw@h:8080"))
        self.assertEqual("http://user@h:1", _mask("http://user@h:1"))

    def test_bank_unreadable_is_treated_as_empty_and_never_overwritten(self):
        """answers.json bị process khác giữ ⇒ PermissionError không được thoát
        ra khỏi bank_get/bank_size (auto.solve chết ⇒ 0 đáp án), và bank_put
        KHÔNG được ghi đè lên dữ liệu của process kia."""
        from core import auto
        with tempfile.TemporaryDirectory() as td:
            bank = Path(td) / "answers.json"
            bank.write_text(json.dumps({"h1": {"answer_text": "cũ", "contest": "atgt"}}),
                            encoding="utf-8")
            before = bank.read_bytes()
            old = auto.BANK_FILE
            auto.BANK_FILE = bank
            real_read = Path.read_text

            def locked(self, *a, **kw):
                if self.name == "answers.json":
                    raise PermissionError(13, "file đang bị process khác giữ")
                return real_read(self, *a, **kw)

            try:
                with patch.object(Path, "read_text", locked):
                    self.assertEqual("", auto.bank_get("h1", "atgt"))
                    self.assertEqual(0, auto.bank_size())
                    auto.bank_put("h2", "mới", "atgt")     # không được ném
            finally:
                auto.BANK_FILE = old
            self.assertEqual(before, bank.read_bytes(), "ghi đè dữ liệu process khác")
            self.assertEqual([], list(Path(td).glob("answers*corrupt*")),
                             "file ĐỌC lỗi không được quarantine")
