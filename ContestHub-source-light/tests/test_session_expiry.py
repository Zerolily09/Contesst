# -*- coding: utf-8 -*-
"""Phiên đăng nhập BHTG hết hạn: câu báo lỗi phải đúng nghĩa, và phải tự
login lại một lần thay vì trả "unknown".

Chạy:  python -m unittest tests.test_session_expiry -v

Hai bug @coordinator xác nhận bằng probe thật (#73):
  BUG-1  `_http_msg(401)` in "kiểm tra lại tài khoản/mật khẩu" khi server trả
         body `{"message":"Phiên đăng nhập đã hết hạn..."}` — đó là HẾT PHIÊN,
         không phải sai mật khẩu. User đi đổi mật khẩu vô ích.
  BUG-2  `status()` / `discover()` gặp 401 thì bỏ cuộc: trả unknown + câu
         BUG-1, dù chỉ cần login lại 1 lần là xong.

Offline hoàn toàn (`tests.mock_http`), không chạm `data/` thật, không gọi site.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.store as store                                  # noqa: E402
from core.contests import BHTG, _http_msg                   # noqa: E402
from tests.mock_http import MockServer, json_reply, reply    # noqa: E402

REAL_DATA = ROOT / "data"

# Server nói rõ lý do trong body — app đang vứt đi.
EXPIRED = '{"message":"Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập lại."}'
WEEK = {"currentWeek": {"weekNo": 7, "endsAt": "2026-12-10T16:59:00Z"},
        "attemptsLeft": 2}
USER = {"user": {"id": 1, "phone": "0900"}}


def _sum_data() -> dict:
    from hashlib import sha256
    if not REAL_DATA.exists():
        return {}
    return {p.name: sha256(p.read_bytes()).hexdigest()
            for p in sorted(REAL_DATA.iterdir()) if p.is_file()}


_BEFORE = _sum_data()


def tearDownModule() -> None:
    assert _sum_data() == _BEFORE, "test đã ghi vào data/ thật"


class ExpiryMessageTests(unittest.TestCase):
    """BUG-1: câu báo lỗi không được đổ cho mật khẩu khi phiên hết hạn."""

    def test_401_message_does_not_blame_the_password(self):
        msg = _http_msg(401)
        self.assertNotIn("mật khẩu", msg,
                         f"401 = chưa xác thực/hết phiên, không phải sai mật khẩu: {msg!r}")

    def test_401_message_points_at_the_session(self):
        msg = _http_msg(401).lower()
        self.assertTrue("phiên" in msg or "hết hạn" in msg,
                        f"401 phải nói phiên hết hạn: {msg!r}")

    def test_status_detail_matches_server_body(self):
        """Đường thật: login OK, rồi `/contest` trả 401 kèm body hết phiên."""
        srv = MockServer()
        self.addCleanup(srv.close)
        srv.on("/api/bff/auth/me", json_reply(USER))
        srv.on("/api/bff/contest", reply(401, EXPIRED))
        srv.on("/api/bff/auth/login", json_reply(USER))
        old = BHTG.origin
        BHTG.origin = srv.url
        self.addCleanup(setattr, BHTG, "origin", old)

        r = BHTG(store.Session(), {"phone": "0900", "password": "pw"}).status()
        detail = r["detail"]
        self.assertNotIn("mật khẩu", detail, r)
        self.assertTrue("phiên" in detail.lower() or "hết hạn" in detail.lower(), r)


class ReloginOn401Tests(unittest.TestCase):
    """BUG-2: 401 sau khi đã có phiên ⇒ login lại MỘT lần rồi thử lại."""

    def setUp(self):
        self.srv = MockServer()
        self.addCleanup(self.srv.close)
        self.srv.on("/api/bff/auth/me", json_reply(USER))
        self.srv.on("/api/bff/auth/login", json_reply(USER))
        old = BHTG.origin
        BHTG.origin = self.srv.url
        self.addCleanup(setattr, BHTG, "origin", old)
        self.a = BHTG(store.Session(), {"phone": "0900", "password": "pw"})

    def _logins(self) -> int:
        return sum(1 for m, p, _, _ in self.srv.requests
                   if p == "/api/bff/auth/login" and m == "POST")

    def test_status_recovers_after_relogin(self):
        self.srv.on("/api/bff/contest", reply(401, EXPIRED), json_reply(WEEK))
        r = self.a.status()
        self.assertTrue(r["ok"], r)                     # không được trả unknown
        self.assertEqual("active", r["state"], r)       # state THẬT, lấy sau login lại
        self.assertEqual(1, self._logins(), "phải login lại ĐÚNG một lần")

    def test_discover_recovers_after_relogin(self):
        self.srv.on("/api/bff/contest", reply(401, EXPIRED), json_reply(WEEK))
        r = self.a.discover()
        self.assertTrue(r["ok"], r)
        self.assertEqual("7", r["current"], r)
        self.assertEqual(1, self._logins(), "phải login lại ĐÚNG một lần")

    def test_bad_password_still_reported_once_and_not_retried_forever(self):
        """Chiều ngược: login lại cũng 401 ⇒ báo lỗi, KHÔNG quay vòng vô hạn."""
        self.srv.on("/api/bff/contest", reply(401, EXPIRED))
        self.srv.on("/api/bff/auth/login", reply(401, '{"message":"sai mật khẩu"}'))
        r = self.a.status()
        self.assertFalse(r["ok"], r)
        self.assertLessEqual(self._logins(), 2, "login lặp vô hạn")


class LoginAcceptsAnyDictTests(unittest.TestCase):
    """BUG-3 (#85/#87): `login()` coi MỌI JSON dict là thành công.

    Đây là gốc của lỗi user gặp: thẻ đỏ "sai mật khẩu" mà app vẫn tưởng đã
    đăng nhập, rồi mọi POST sau chạy như guest.
    """

    FAILURES = [
        '{"message":"Số điện thoại hoặc mật khẩu không đúng"}',
        '{"error":"invalid credentials","statusCode":401}',
        '{"message":"ThrottlerException: Too Many Requests"}',
        '{"user":{}}',
        '{}',
    ]

    def _login(self, body: str) -> dict:
        srv = MockServer()
        self.addCleanup(srv.close)
        srv.on("/api/bff/auth/me", json_reply(USER))
        srv.on("/api/bff/contest", json_reply(WEEK))
        srv.on("/api/bff/auth/login", reply(200, body))
        old = BHTG.origin
        BHTG.origin = srv.url
        self.addCleanup(setattr, BHTG, "origin", old)
        return BHTG(store.Session(), {"phone": "0900", "password": "pw"}).login()

    def test_error_bodies_are_not_a_successful_login(self):
        for body in self.FAILURES:
            r = self._login(body)
            self.assertFalse(r["ok"], f"body {body} bị coi là đăng nhập thành công: {r}")

    def test_real_user_still_logs_in(self):
        """Chiều ngược: body thật vẫn phải `ok` — guard không được quá tay."""
        r = self._login(json.dumps(USER))
        self.assertTrue(r["ok"], r)


class ResumeShortPaperTests(unittest.TestCase):
    """BUG-4 (#85/#87): đường "resume" không có key `missing` ⇒ nộp 3/20 câu.

    Người dùng mất lượt thi thật. `questionCount` đã có sẵn từ `open_attempt`.
    """

    class _S:
        def __init__(self):
            self.puts, self.posts = [], []

        def request(self, method, url, body, ctype=None, referer=None, **kw):
            self.puts.append(json.loads(body))
            return 200, url, ""

        def post_json(self, url, obj, referer="", **kw):
            self.posts.append(url)
            return 200, url, '{"correctCount": 3, "questionCount": 20}'

    QS = [{"index": i, "options": [{"key": "A"}]} for i in range(3)]

    def test_short_paper_without_missing_key_is_refused(self):
        s = self._S()
        r = BHTG(s, {}).submit({"attemptId": "R1", "questionCount": 20,
                                "questions": self.QS},
                               {str(i): "A" for i in range(3)})
        self.assertFalse(r["ok"], r)
        self.assertEqual([], s.posts, "đã nộp bài thiếu câu ⇒ mất lượt")

    def test_paper_without_question_count_still_submits(self):
        """`questionCount` vắng ⇒ KHÔNG được chặn (#116.2).

        Đề cũ lưu từ trước không có key đó vẫn phải nộp được. Chặn theo
        `len(questions) < questionCount` mà `questionCount` là None thì
        `int < None` nổ TypeError hoặc chặn oan cả đề đủ câu.
        """
        s = self._S()
        qs = [{"index": i, "options": [{"key": "A"}]} for i in range(3)]
        r = BHTG(s, {}).submit({"attemptId": "R1", "questions": qs},
                               {str(i): "A" for i in range(3)})
        self.assertTrue(r["ok"], r)
        self.assertEqual(1, len(s.posts))

    def test_full_paper_still_submits(self):
        """Chiều ngược: đủ câu thì vẫn nộp — guard không được chặn đề tốt."""
        s = self._S()
        qs = [{"index": i, "options": [{"key": "A"}]} for i in range(20)]
        r = BHTG(s, {}).submit({"attemptId": "R1", "questionCount": 20,
                                "questions": qs},
                               {str(i): "A" for i in range(20)})
        self.assertTrue(r["ok"], r)
        self.assertEqual(1, len(s.posts))


ATTEMPT = {"attemptId": "A1", "questionCount": 1,
           "questions": [{"index": 0, "content": "Câu 1?",
                          "options": [{"key": "A", "text": "A"}]}]}


class OpenAttemptRetryTests(unittest.TestCase):
    """BUG-5 (#90): `open_attempt()` không được hưởng retry như status/discover.

    POST `/quiz/attempts` → 401 rồi 200: server sẵn sàng trao đề ở lần thử lại,
    app bỏ cuộc (logins=0) và bảo user "đăng nhập lại". Tệ hơn: user mở lại
    mù ⇒ có thể đốt lượt.
    """

    def setUp(self):
        self.srv = MockServer()
        self.addCleanup(self.srv.close)
        self.srv.on("/api/bff/auth/me", json_reply(USER))
        self.srv.on("/api/bff/auth/login", json_reply(USER))
        old = BHTG.origin
        BHTG.origin = self.srv.url
        self.addCleanup(setattr, BHTG, "origin", old)
        self.a = BHTG(store.Session(), {"phone": "0900", "password": "pw"})

    def _logins(self) -> int:
        return sum(1 for m, p, _, _ in self.srv.requests
                   if p == "/api/bff/auth/login" and m == "POST")

    def test_open_recovers_after_relogin(self):
        self.srv.on("/api/bff/quiz/attempts", reply(401, EXPIRED),
                    json_reply(ATTEMPT))
        r = self.a.open_attempt()
        self.assertTrue(r["ok"], r)
        self.assertEqual("A1", r["attemptId"], r)
        self.assertEqual(1, self._logins(), "phải login lại ĐÚNG một lần")


class AnswerPutRejectedTests(unittest.TestCase):
    """BUG-6 (#89): PUT đáp án trả 200 kèm lỗi vẫn bị coi là đã ghi.

    `if c not in (200, 204)` chỉ xét MÃ. Câu "đã hết giờ" không được ghi, app
    vẫn nộp và báo điểm cao hơn thực tế — user không biết câu nào bị bỏ.
    """

    class _S:
        def __init__(self, put_body):
            self.put_body = put_body
            self.puts, self.posts = [], []

        def request(self, method, url, body, ctype=None, referer=None, **kw):
            self.puts.append(json.loads(body))
            return 200, url, self.put_body

        def post_json(self, url, obj, referer="", **kw):
            self.posts.append(url)
            return 200, url, '{"correctCount":1,"questionCount":1}'

    def test_put_200_with_error_message_is_not_silently_ignored(self):
        s = self._S('{"message":"Câu này đã hết giờ"}')
        r = BHTG(s, {}).submit(
            {"attemptId": "A1", "questionCount": 1,
             "questions": [{"index": 0, "options": [{"key": "A"}]}]},
            {"0": "A"})
        self.assertFalse(r["ok"], r)

    def test_put_empty_204_still_accepted(self):
        """Chiều ngược: server thật trả 204 body rỗng — KHÔNG được chặn."""
        s = self._S("")
        r = BHTG(s, {}).submit(
            {"attemptId": "A1", "questionCount": 1,
             "questions": [{"index": 0, "options": [{"key": "A"}]}]},
            {"0": "A"})
        self.assertTrue(r["ok"], r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
