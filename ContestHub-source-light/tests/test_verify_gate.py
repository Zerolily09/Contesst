"""Kiểm tra đường 'trang thi bắt xác minh người thật' → UI mở cửa sổ cho user.

Không gọi mạng: dựng adapter BHTG với Session giả, trả body của Cloudflare.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


class _FakeSession:
    """Session tối thiểu: mọi request trả cùng (code, headers, body)."""

    def __init__(self, code, body, headers=None):
        self.code, self.body, self.headers = code, body, headers or {}
        self.deadline = 0.0

    def get(self, url, timeout=30):
        return self.code, self.headers, self.body

    def post_json(self, url, payload, referer="", timeout=30):
        return self.code, self.headers, self.body

    def post(self, url, data, headers=None, timeout=30, referer=""):
        return self.code, self.headers, self.body


CF_BODY = (
    "<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>"
    "<div id='cf-chl-widget'>Vui lòng xác minh bạn không phải máy</div>"
    "</body></html>"
)


class VerifyGate(unittest.TestCase):
    def _bhtg(self, code, body):
        from core.contests import BHTG
        return BHTG(_FakeSession(code, body), {"phone": "0900000000", "password": "x"})

    def test_login_reports_need_verify(self):
        from unittest.mock import patch
        with patch.object(__import__("core.contests", fromlist=["BHTG"]).BHTG,
                          "origin", "https://cuocthi.div.gov.vn"):
            r = self._bhtg(403, CF_BODY).login()
        self.assertFalse(r.get("ok"))
        self.assertTrue(r.get("need_verify"), r)
        self.assertTrue(str(r.get("url") or "").startswith("https://"))

    def test_login_html_200_reports_need_verify(self):
        # Cloudflare trả 200 + trang challenge (không phải JSON) — vẫn phải nhận ra
        from unittest.mock import patch
        with patch.object(__import__("core.contests", fromlist=["BHTG"]).BHTG,
                          "origin", "https://cuocthi.div.gov.vn"):
            r = self._bhtg(200, CF_BODY).login()
        self.assertTrue(r.get("need_verify"), r)
        self.assertEqual("https://cuocthi.div.gov.vn/", r.get("url"))

    def test_normal_error_is_not_verify(self):
        r = self._bhtg(401, '{"message":"Sai mật khẩu"}').login()
        self.assertFalse(r.get("need_verify"), r)
        self.assertIn("mật khẩu", (r.get("msg") or "").lower())

    def test_login_uses_site_page_for_human_verification(self):
        from unittest.mock import patch
        with patch.object(__import__("core.contests", fromlist=["BHTG"]).BHTG,
                          "origin", "https://cuocthi.div.gov.vn"):
            r = self._bhtg(403, CF_BODY).login()
        self.assertTrue(r.get("need_verify"), r)
        self.assertEqual("https://cuocthi.div.gov.vn/", r.get("url"))

    def test_open_attempt_propagates_need_verify(self):
        a = self._bhtg(403, CF_BODY)
        a._logged_in = lambda: False          # ép đi qua nhánh login
        r = a.open_attempt()
        self.assertTrue(r.get("need_verify"), r)
        self.assertIn("url", r)

    def test_open_attempt_gate_on_attempts_post(self):
        # Đã đăng nhập, nhưng POST tạo đề bị chặn ⇒ vẫn phải trả cờ
        a = self._bhtg(403, CF_BODY)
        a._logged_in = lambda: True
        r = a.open_attempt()
        self.assertTrue(r.get("need_verify"), r)


class VerifyUiWiring(unittest.TestCase):
    def test_ui_handles_need_verify(self):
        js = (ROOT / "ui" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function offerVerify", js)
        self.assertGreaterEqual(js.count("need_verify"), 2)
        self.assertIn("BRIDGE.call('open_verify'", js)
        self.assertIn("BRIDGE.call('finish_verify'", js)
        self.assertIn("await _startExam(contestKey)", js)

    def test_bridge_needs_verify_calls(self):
        js = (ROOT / "ui" / "js" / "bridge.js").read_text(encoding="utf-8")
        self.assertIn("'open_verify'", js)
        self.assertIn("'finish_verify'", js)
        self.assertIn("open_verify:", js)
        self.assertIn("finish_verify:", js)

    def test_verify_modal_is_small(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="modal-verify"', html)
        self.assertIn('id="verify-msg"', html)

    def test_cookie_transfer_filters_host_and_expiry(self):
        from http.cookies import SimpleCookie
        from core.store import Session
        from app_web import _copy_verify_cookies
        class Win:
            def get_current_url(self):
                return "https://cuocthi.div.gov.vn/"
            def get_cookies(self):
                good = SimpleCookie()
                good.load("session=abc; Domain=cuocthi.div.gov.vn; Path=/; HttpOnly; Secure")
                bad = SimpleCookie()
                bad.load("leak=secret; Domain=evil.example; Path=/")
                return [good, bad]
        s = Session("")
        self.assertEqual(_copy_verify_cookies(Win(), s, "cuocthi.div.gov.vn"), 1)
        self.assertEqual([(c.name, c.value) for c in s.jar], [("session", "abc")])

    def test_cookie_transfer_rejects_redirect_host(self):
        from core.store import Session
        from app_web import _copy_verify_cookies
        class Win:
            def get_current_url(self):
                return "https://evil.example/"
            def get_cookies(self):
                return []
        with self.assertRaises(ValueError):
            _copy_verify_cookies(Win(), Session(""), "cuocthi.div.gov.vn")


class OpenSiteGuard(unittest.TestCase):
    def test_rejects_foreign_host(self):
        src = (ROOT / "app_web.py").read_text(encoding="utf-8")
        body = src[src.index("def open_site"):src.index("def open_external")]
        self.assertIn("REGISTRY", body, "phải chặn host lạ bằng REGISTRY")
        self.assertIn("allowed", body)


if __name__ == "__main__":
    unittest.main()
