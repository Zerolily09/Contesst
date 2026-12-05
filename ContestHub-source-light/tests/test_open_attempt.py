# -*- coding: utf-8 -*-
"""`BHTG.open_attempt` phải lấy ĐỦ câu khi trang chậm.

Bug thật: `Api.open_attempt` có hạn tổng 25s, còn `BHTG.open_attempt` tải 19 câu
còn lại TUẦN TỰ, mỗi câu timeout=20s. Trang chậm ~2s/câu ⇒ hết hạn giữa chừng ⇒
đề chỉ còn 4/20 câu, `missing=16` ⇒ app từ chối nộp ("đề mở thiếu 16 câu").

Sửa: tải câu SONG SONG + nới hạn tổng lên 60s.

Chạy: python -m unittest tests.test_open_attempt -v
Không mạng thật, không đụng data/.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.store as store                            # noqa: E402
from core.contests import BHTG                        # noqa: E402

N = 20


class _Resp:
    def __init__(self, url, body):
        self.status, self._url, self._body = 200, url, body

    def geturl(self):
        return self._url

    def read(self, n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOp:
    """Opener giả của `Session`: trả JSON theo URL, ngủ `delay` giây mỗi câu.

    Đếm số request SONG SONG để chứng minh tải câu chạy đồng thời, không phải
    tuần tự (đo bằng số request tối đa cùng lúc — không phụ thuộc máy).
    """

    def __init__(self, delay=0.05, fail_refs=(), post_delay=0.0):
        self.delay = delay
        self.post_delay = post_delay
        self.fail_refs = set(fail_refs)
        self.lock = threading.Lock()
        self.live = 0
        self.max_live = 0
        self.calls = 0

    def open(self, req, timeout=None):
        url = req.full_url
        with self.lock:
            self.calls += 1
            self.live += 1
            self.max_live = max(self.max_live, self.live)
        try:
            # Session.request CẮT timeout theo hạn còn lại ⇒ treo = TimeoutError.
            # urlopen TỪ CHỐI ngay khi timeout < thời gian đáp — giống vậy.
            slow = self.delay if "/questions/" in url else self.post_delay
            if timeout is not None and slow > timeout:
                raise TimeoutError("timed out")
            time.sleep(slow)
            if "/api/bff/auth/me" in url:
                body = {"user": {"phone": "0900"}}
            elif url.endswith("/api/bff/quiz/attempts"):
                body = {"attemptId": "A1",
                        "questionRefs": list(range(N)),
                        "question": {"index": 0, "content": "c0",
                                     "options": [{"key": "A", "text": "A"}]}}
            elif "/questions/" in url:
                i = int(url.rsplit("/", 1)[1].split("?")[0])
                if i in self.fail_refs:
                    body = {"message": "lỗi tạm"}
                else:
                    body = {"question": {"index": i, "content": "c%d" % i,
                                         "options": [{"key": "A", "text": "A"}]}}
            else:
                body = {}
            return _Resp(url, json.dumps(body).encode())
        finally:
            with self.lock:
                self.live -= 1


def _attempt_body(refs=None):
    return {"attemptId": "A1", "questionRefs": refs if refs is not None else list(range(N)),
            "question": {"index": 0, "content": "c0",
                         "options": [{"key": "A", "text": "A"}]}}


class OpenAttemptLoadsAllQuestions(unittest.TestCase):
    """BHTG: đề 20 câu, trang chậm — phải lấy đủ, không được cụt."""

    def _session(self, op):
        s = store.Session()
        s.op = op
        return s

    def test_slow_site_still_returns_all_questions(self):
        """19 câu × 0.05s chậm: tuần tự = 0.95s, song song ≈ 0.2s.

        Trước khi sửa: hạn tổng 25s + tải tuần tự ⇒ mỗi câu chậm hơn ~1.3s là
        đề cụt. Sau khi sửa: đủ 20 câu, `missing` = 0.
        """
        op = _FakeOp(delay=0.05)
        s = self._session(op)
        a = BHTG(s, {"phone": "0900", "password": "pw"})
        a._logged_in = lambda: True
        t0 = time.monotonic()
        r = a.open_attempt()
        el = time.monotonic() - t0
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(N, len(r["questions"]), r)
        self.assertEqual(0, r["missing"], r)
        self.assertEqual(N, r["questionCount"], r)
        # SONG SONG: nhiều request cùng lúc (tuần tự thì max_live = 1).
        self.assertGreaterEqual(op.max_live, 4,
                                "câu phải tải SONG SONG, không tuần tự")
        # Và tổng thời gian phải nhỏ hơn nhiều so với tải tuần tự.
        self.assertLess(el, N * op.delay, "tổng %.2fs — tải tuần tự" % el)

    def test_failed_question_is_counted_and_explained(self):
        """1 câu lỗi ⇒ `missing` đúng + có lý do để hiện cho user."""
        op = _FakeOp(delay=0.0, fail_refs=[3, 7])
        s = self._session(op)
        a = BHTG(s, {"phone": "0900", "password": "pw"})
        a._logged_in = lambda: True
        r = a.open_attempt()
        self.assertTrue(r.get("ok"), r)
        self.assertEqual(N - 2, len(r["questions"]), r)
        self.assertEqual(2, r["missing"], r)
        self.assertTrue(r.get("missingNote"), "phải có lý do để hiện ra UI")

    def test_deadline_still_caps_the_whole_open(self):
        """Trang treo: vẫn phải dừng trong hạn, không treo vô hạn.

        POST tạo đề treo ⇒ `Session.request` trả code 0 ⇒ `open_attempt` báo
        lỗi, KHÔNG phải đề cụt. Phải dừng trong hạn.
        """
        op = _FakeOp(delay=2.0, post_delay=2.0)
        s = self._session(op)
        s.deadline = time.monotonic() + 1.0
        a = BHTG(s, {"phone": "0900", "password": "pw"})
        a._logged_in = lambda: True
        t0 = time.monotonic()
        r = a.open_attempt()
        el = time.monotonic() - t0
        self.assertFalse(r.get("ok"), "treo mà vẫn báo mở được: %r" % (r,))
        self.assertLess(el, 20.0, "mất %.1fs — không có hạn tổng" % el)

    def test_deadline_caps_question_loading(self):
        """Câu hỏi treo ⇒ đề cụt nhưng vẫn trong hạn, KHÔNG treo vô hạn."""
        op = _FakeOp(delay=5.0)
        s = self._session(op)
        s.deadline = time.monotonic() + 2.0
        a = BHTG(s, {"phone": "0900", "password": "pw"})
        a._logged_in = lambda: True
        t0 = time.monotonic()
        r = a.open_attempt()
        el = time.monotonic() - t0
        self.assertTrue(r.get("ok"), r)
        self.assertLess(el, 20.0, "mất %.1fs — không có hạn tổng" % el)
        self.assertGreater(r["missing"], 0, "treo ⇒ phải báo thiếu câu")


class OpenAttemptBudgetMatchesBridge(unittest.TestCase):
    """Hạn backend và mốc chờ UI phải khớp (không lệch như lần trước)."""

    def test_bridge_cap_wider_than_backend_budget(self):
        import re
        src = (ROOT / "app_web.py").read_text(encoding="utf-8")
        body = re.search(r"^class Api\b.*?(?=^class |^def )", src, re.S | re.M)
        m = re.search(r"^    def open_attempt\(.*?(?=^    def )", body.group(0), re.S | re.M)
        self.assertTrue(m, "không thấy Api.open_attempt")
        b = re.search(r"s\.deadline\s*=\s*[^+\n]*\+\s*([0-9.]+)", m.group(0))
        self.assertTrue(b, "Api.open_attempt phải có ngân sách thời gian")
        budget = float(b.group(1))
        self.assertGreaterEqual(budget, 45.0,
                                "hạn %s quá ngắn cho đề 20 câu tải song song" % budget)

        js = (ROOT / "ui" / "js" / "bridge.js").read_text(encoding="utf-8")
        cap = re.search(r"CAP_MS\s*=\s*\{(.*?)\n  \};", js, re.S)
        cm = re.search(r"open_attempt:\s*(\d+)", cap.group(1))
        self.assertTrue(cm, "bridge.js không có mốc open_attempt")
        cap_ms = int(cm.group(1))
        self.assertGreater(cap_ms, budget * 1000,
                           "mốc chờ UI phải rộng hơn ngân sách backend")
        self.assertLessEqual(cap_ms, 600_000, "mốc chờ quá lỏng")


if __name__ == "__main__":
    unittest.main(verbosity=2)
