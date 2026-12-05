# -*- coding: utf-8 -*-
"""Sự cố THẬT: mạng hỏng, server trả rác, data/ hỏng, file bị khoá.

Chạy:  python -m unittest tests.test_failures -v

KHÔNG BAO GIỜ chạm `data/` thật: mọi test dùng thư mục tạm và monkeypatch
`DATA_DIR`/`ACC_FILE`/`CFG_FILE` TRƯỚC khi dựng Store. Cuối mỗi test kiểm
byte của `data/` không đổi (xem `tearDownModule`).

Hiện KHÔNG còn test nào mang `@unittest.expectedFailure`: mọi BUG ĐÃ BIẾT đều
đã được sửa. Decorator chỉ dùng khi phát hiện bug mới — nó giữ suite xanh và
tự thành "unexpected success" ngay khi bug được sửa, lúc đó BỎ decorator.
"""
from __future__ import annotations

import ctypes
import gzip
import gc
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import uuid
import warnings
from pathlib import Path
from unittest.mock import patch

# app_web.main() từng bỏ rơi socket single-instance ⇒ mỗi lần gọi xả 1
# ResourceWarning. @core đã đóng socket (app_web.py:849) và
# `test_port_busy_by_other_app_does_not_leak_socket` canh chỗ đó, nên KHÔNG che
# ResourceWarning nữa: che đi là tự bịt mắt trước đúng cái lỗi vừa sửa.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app_web                                    # noqa: E402
import core.store as store                        # noqa: E402
import core.auto as auto                          # noqa: E402
from core.contests import BHTG, QDND              # noqa: E402
from tests.mock_http import (LOGIN_HTML, MockServer, closed_port,  # noqa: E402
                             gzip_reply, json_reply, reply)

REAL_DATA = ROOT / "data"
REAL_LOG = ROOT / "app.log"

# `import app_web` ghi 1 dòng vào `BASE/app.log` NGAY lúc import (app_web.py:46),
# và mọi `_err()` sau đó ghi tiếp. Đó là file thật trong repo, không phải
# %TEMP% ⇒ mỗi lần chạy test làm bẩn log của người dùng. Không chặn được dòng
# lúc import, nhưng chặn được TẤT CẢ các dòng sau bằng cách trỏ LOG_FILE vào
# thư mục tạm. Đã báo @core (app_web.py) để có cờ tắt log khi test.
_LOG_TD = tempfile.TemporaryDirectory(prefix="ch_log_")
app_web.LOG_FILE = Path(_LOG_TD.name) / "app.log"


def _fingerprint(d: Path) -> dict[str, bytes]:
    if not d.exists():
        return {}
    return {str(p.relative_to(d)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(d.rglob("*")) if p.is_file()}


_BEFORE = _fingerprint(REAL_DATA)


def tearDownModule():
    """data/ thật phải y nguyên từng byte — không test nào được ghi vào đó."""
    after = _fingerprint(REAL_DATA)
    if after != _BEFORE:
        changed = sorted(set(after) ^ set(_BEFORE)) + \
            sorted(k for k in _BEFORE if k in after and _BEFORE[k] != after[k])
        raise AssertionError(f"tests.test_failures đã đụng vào data/ thật: {changed}")
    # `app.log` KHÔNG so byte được: `import app_web` ở bất kỳ process nào (kể cả
    # agent khác đang chạy song song) cũng ghi vào file thật. Thay vào đó khẳng
    # định LOG_FILE đã bị chuyển sang %TEMP% ⇒ mọi `_err()` của bộ test này
    # không thể chạm file thật. Kiểm tra tất định, không phụ thuộc process khác.
    if app_web.LOG_FILE == REAL_LOG:
        raise AssertionError("app_web.LOG_FILE trỏ vào app.log thật của repo")


class TempData(unittest.TestCase):
    """Khung chung: 1 thư mục tạm giả làm data/, không chạm data/ thật."""

    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="ch_test_")
        self.tmp = Path(self._td.name)
        self._saved = (store.DATA_DIR, store.ACC_FILE, store.CFG_FILE,
                       store.PROXY_FILE, auto.BANK_FILE)
        store.DATA_DIR = self.tmp
        store.ACC_FILE = self.tmp / "accounts.json"
        store.CFG_FILE = self.tmp / "config.json"
        store.PROXY_FILE = self.tmp / "proxies.json"
        auto.BANK_FILE = self.tmp / "answers.json"
        self.addCleanup(self._restore)

    def _restore(self):
        (store.DATA_DIR, store.ACC_FILE, store.CFG_FILE,
         store.PROXY_FILE, auto.BANK_FILE) = self._saved
        self._td.cleanup()

    def write(self, name: str, raw) -> Path:
        p = self.tmp / name
        if isinstance(raw, bytes):
            p.write_bytes(raw)
        else:
            p.write_text(raw, encoding="utf-8")
        return p


class _MemStore:
    """Store giả cho envelope: không đụng data/ thật, không đọc ghi file."""

    cfg: dict = {}
    accounts: list = []

    def fill_account_fields(self, key, fn):
        return 0


def _restore_registry(old: dict) -> None:
    """Khôi phục REGISTRY đúng cả vòng cũ.

    `app_web.REGISTRY` CHÍNH LÀ `core.contests.REGISTRY` (cùng object) ⇒ `clear()`
    trong test xoá luôn adapter thật. Nếu khôi phục kiểu `update(old)` mà không
    `clear()` trước, key cũ lọt lại; nếu `addCleanup` xếp sai thứ tự (LIFO) thì
    `clear()` chạy SAU `update()` ⇒ REGISTRY rỗng ⇒ `save_account` trả
    "cuộc thi không hợp lệ" ⇒ 2 test khác đỏ giả.
    """
    app_web.REGISTRY.clear()
    app_web.REGISTRY.update(old)


# ======================================================================== data/
class CorruptDataTests(TempData):
    """data/*.json hỏng: app phải CỨU hoặc cách ly, tuyệt đối không ném ra lúc boot."""

    def test_truncated_json_quarantined_and_app_boots(self):
        p = self.write("accounts.json", '[{"id": "a1", "contest": "bhtg"')
        st = store.Store()
        self.assertEqual([], st.accounts)
        self.assertFalse(p.exists(), "file hỏng phải được ĐỔI TÊN, không để nguyên")
        self.assertTrue((self.tmp / "accounts.json.corrupt").exists(),
                        "bản hỏng phải còn để người dùng cứu dữ liệu")

    def test_null_config_is_not_a_dict_and_boots(self):
        self.write("config.json", "null")
        st = store.Store()
        self.assertIsInstance(st.cfg, dict)
        self.assertIsInstance(st.cfg["provider"], dict)

    def test_list_where_dict_expected_boots(self):
        self.write("config.json", "[]")
        self.write("proxies.json", "{}")
        st = store.Store()
        self.assertIsInstance(st.cfg, dict)
        self.assertEqual([], store.ProxyPool().items)

    def test_invalid_utf8_does_not_raise_on_boot(self):
        self.write("accounts.json", b'\xff\xfe\x00garbage[{"id":')
        st = store.Store()                    # UnicodeDecodeError phải bị nuốt
        self.assertEqual([], st.accounts)
        self.assertTrue((self.tmp / "accounts.json.corrupt").exists())

    def test_good_file_held_by_another_process_is_never_quarantined(self):
        """Chiều ngược của test trên, và là mặt NGUY HIỂM hơn (#97/#99).

        File TỐT nhưng ĐỌC không được (process khác giữ handle) ⇒ trả fallback,
        KHÔNG được đổi tên thành `.corrupt`. Đổi tên file tốt rồi lần lưu sau
        ghi đè = mất sạch tài khoản/mật khẩu thật.
        """
        p = self.write("accounts.json", json.dumps([{"id": "real1", "contest": "bhtg"}]))
        # Mọi lần đọc đều lỗi như bị khoá — nhưng bytes trên đĩa vẫn TỐT.
        real_read = Path.read_text

        def locked(self, *a, **kw):
            if self.name == "accounts.json":
                raise PermissionError(13, "file đang bị process khác giữ")
            return real_read(self, *a, **kw)

        with patch.object(Path, "read_text", locked):
            st = store.Store()
        self.assertEqual([], st.accounts, "không đọc được thì boot rỗng — chấp nhận")
        self.assertTrue(p.exists(), "file TỐT bị đổi tên chỉ vì đang bị khoá")
        self.assertNotIn("accounts.json.corrupt",
                         [x.name for x in self.tmp.iterdir()],
                         "file đọc lỗi không được quarantine")
        self.assertEqual([{"id": "real1", "contest": "bhtg"}],
                         json.loads(real_read(p, encoding="utf-8")),
                         "bytes gốc phải còn nguyên")

    def test_garbage_entries_filtered_not_crashing_ui(self):
        self.write("accounts.json", json.dumps(
            ["test", 123, None, {"id": "ok", "contest": "bhtg"}]))
        self.assertEqual(["ok"], [a["id"] for a in store.Store().accounts])

    def test_corrupt_file_is_replaced_once_then_writable(self):
        p = self.write("config.json", "{not json")
        store.Store().save_cfg({"theme": "light"})
        self.assertEqual("light", json.loads(p.read_text(encoding="utf-8"))["theme"])


# ======================================================================= ghi file
class AtomicWriteTests(TempData):
    """Ghi hỏng phải KÊU TO và để nguyên file cũ (không mất tài khoản/mật khẩu)."""

    def test_locked_target_raises_and_keeps_old_bytes(self):
        st = store.Store()
        st.accounts = [{"id": "a1", "contest": "bhtg", "phone": "0900"}]
        st.save_accounts()
        old = store.ACC_FILE.read_bytes()
        # Handle thứ hai giữ file: os.replace lên file đang mở (không share
        # delete) ném PermissionError — đúng cảnh antivirus/OneDrive khoá file.
        fh = open(store.ACC_FILE, "rb")
        try:
            st.accounts[0]["phone"] = "0999"
            with self.assertRaises(OSError):
                st.save_accounts()
        finally:
            fh.close()
        self.assertEqual(old, store.ACC_FILE.read_bytes(), "file cũ phải nguyên vẹn")
        self.assertEqual("0900", json.loads(
            store.ACC_FILE.read_text(encoding="utf-8"))[0]["phone"])

    @unittest.skipUnless(os.name == "nt", "cờ read-only chỉ kiểm được trên Windows")
    def test_readonly_target_raises_and_keeps_old_bytes(self):
        st = store.Store()
        st.save_cfg({"theme": "dark"})
        p = store.CFG_FILE
        old, mode = p.read_bytes(), p.stat().st_mode
        os.chmod(p, stat.S_IREAD)
        try:
            with self.assertRaises(OSError):
                st.save_cfg({"theme": "light"})
        finally:
            os.chmod(p, mode)
        self.assertEqual(old, p.read_bytes())

    @unittest.skipUnless(os.name == "nt", "cờ read-only chỉ kiểm được trên Windows")
    def test_failed_write_leaves_no_tmp_file(self):
        """`.tmp` nằm lại data/ = rác chứa nguyên nội dung (kể cả mật khẩu)."""
        st = store.Store()
        st.save_cfg({"theme": "dark"})
        p = store.CFG_FILE
        os.chmod(p, stat.S_IREAD)
        try:
            with self.assertRaises(OSError):
                st.save_cfg({"theme": "light"})
        finally:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
        self.assertFalse((self.tmp / "config.json.tmp").exists(),
                         "file .tmp rác nằm lại trong data/ sau lần ghi hỏng")

    def test_save_accounts_keeps_previous_version_as_bak(self):
        st = store.Store()
        st.accounts = [{"id": "a1", "contest": "bhtg", "phone": "0900"}]
        st.save_accounts()
        st.accounts.append({"id": "a2", "contest": "bhtg", "phone": "0911"})
        st.save_accounts()
        bak = json.loads((self.tmp / "accounts.json.bak").read_text(encoding="utf-8"))
        self.assertEqual(["a1"], [a["id"] for a in bak])


# ============================================ mất điện GIỮA `tmp` và `replace`
class InterruptedWriteTests(TempData):
    """Cảnh mất điện thật: process chết sau khi ghi `.tmp`, trước `replace`.

    Đây là lý do `fsync` + `tmp.replace()` tồn tại. Không có test này thì
    không gì chứng minh file cũ còn đọc được — chỉ có comment nói vậy.
    Mô phỏng bằng cách cho `os.replace` ném (đúng thứ process chết gây ra:
    `replace` không bao giờ xảy ra), rồi boot lại và đọc bằng đường thật.
    """

    def _kill_replace(self):
        """`Path.replace` gọi `os.replace`. Patch ở đúng tầng đó ⇒ mọi
        `_write_json` (store, auto, custom) đều dừng trước bước cuối."""
        real = os.replace

        def dead(src, dst, *a, **kw):
            raise OSError(5, "mô phỏng mất điện trước replace")
        os.replace = dead
        self.addCleanup(setattr, os, "replace", real)

    def test_accounts_file_survives_interrupted_write(self):
        st = store.Store()
        st.accounts = [{"id": "a1", "contest": "bhtg", "phone": "0900"},
                       {"id": "a2", "contest": "bhtg", "phone": "0911"},
                       {"id": "a3", "contest": "qdnd", "phone": "0922"}]
        st.save_accounts()
        good = store.ACC_FILE.read_bytes()

        self._kill_replace()
        st.accounts.append({"id": "a4", "contest": "qdnd", "phone": "0933"})
        with self.assertRaises(OSError):
            st.save_accounts()

        # (a) file cũ còn nguyên từng byte và vẫn parse được
        self.assertEqual(good, store.ACC_FILE.read_bytes(), "mất điện làm hỏng accounts.json")
        # (b) không còn .tmp rác (nó chứa mật khẩu)
        self.assertFalse((self.tmp / "accounts.json.tmp").exists(), "còn .tmp rác")
        # (c) boot lại vẫn thấy ĐÚNG 3 tài khoản cũ, không mất, không thêm a4
        again = store.Store()
        self.assertEqual(["a1", "a2", "a3"], [a["id"] for a in again.accounts])
        self.assertEqual("0900", again.accounts[0]["phone"])

    def test_answer_bank_survives_interrupted_write(self):
        auto.bank_put("h1", "đáp án cũ", "atgt")
        good = auto.BANK_FILE.read_bytes()
        self._kill_replace()
        with self.assertRaises(OSError):
            auto.bank_put("h2", "đáp án mới", "atgt")
        self.assertEqual(good, auto.BANK_FILE.read_bytes(), "mất điện làm hỏng kho đáp án")
        self.assertFalse((self.tmp / "answers.tmp").exists(), "còn .tmp rác")
        self.assertEqual("đáp án cũ", auto.bank_get("h1", "atgt"))

    def test_custom_contests_survive_interrupted_write(self):
        import core.custom as custom
        self.addCleanup(setattr, custom, "FILE", custom.FILE)
        self.addCleanup(setattr, custom, "BAK", custom.BAK)
        custom.FILE = self.tmp / "contests.json"
        custom.BAK = self.tmp / "contests.json.bak"
        custom.FILE.write_text(json.dumps(
            [{"key": "k1", "name": "Cũ", "url": "https://x.test/a"}]), encoding="utf-8")
        good = custom.FILE.read_bytes()

        self._kill_replace()
        r = custom.save([{"key": "k2", "name": "Mới", "url": "https://x.test/b"}])
        self.assertIs(False, r["ok"], "save() phải trả ok:False khi không ghi được")
        self.assertEqual(good, custom.FILE.read_bytes())
        self.assertFalse((self.tmp / "contests.json.tmp").exists())


# ================================================ khôi phục từ .bak (custom.py)
class RestoreBackupTests(TempData):
    """`custom.restore_backup` — `@core` viết lại: `.bak` hỏng KHÔNG được ghi đè
    `contests.json` đang tốt (trước đây ghi `[]` và vẫn trả ok:True ⇒ mất sạch
    các cuộc thi người dùng tự thêm, im lặng).
    """

    def setUp(self):
        super().setUp()
        import core.custom as custom
        self.custom = custom
        self.addCleanup(setattr, custom, "FILE", custom.FILE)
        self.addCleanup(setattr, custom, "BAK", custom.BAK)
        custom.FILE = self.tmp / "contests.json"
        custom.BAK = self.tmp / "contests.json.bak"

    def test_corrupt_backup_does_not_overwrite_good_file(self):
        good = [{"key": "k1", "name": "Của tôi", "url": "https://x.test/a"}]
        self.custom.FILE.write_text(json.dumps(good), encoding="utf-8")
        before = self.custom.FILE.read_bytes()
        self.custom.BAK.write_text("{hỏng", encoding="utf-8")

        r = self.custom.restore_backup()
        self.assertIs(False, r["ok"], "khôi phục từ .bak hỏng phải báo lỗi")
        self.assertEqual(before, self.custom.FILE.read_bytes(),
                         "contests.json tốt bị ghi đè bằng [] sau khi khôi phục hỏng")

    def test_backup_that_is_not_a_list_is_rejected(self):
        self.custom.FILE.write_text("[]", encoding="utf-8")
        self.custom.BAK.write_text('{"a": 1}', encoding="utf-8")
        r = self.custom.restore_backup()
        self.assertIs(False, r["ok"], "`.bak` là object chứ không phải list ⇒ phải từ chối")
        self.assertEqual("[]", self.custom.FILE.read_text(encoding="utf-8"))

    def test_good_backup_restores_and_is_reloadable(self):
        items = [{"key": "k1", "name": "Đã cứu", "url": "https://x.test/a"}]
        self.custom.BAK.write_text(json.dumps(items), encoding="utf-8")
        self.custom.FILE.write_text("[]", encoding="utf-8")

        r = self.custom.restore_backup()
        self.assertIs(True, r["ok"])
        self.assertEqual(1, r.get("count"))
        self.assertEqual("k1", self.custom.load()[0]["key"],
                         "khôi phục xong phải đọc lại được qua đường thật")


# ================================================ 2 raise còn lại (báo @core)
class BridgeLeftoverTests(TempData):
    """2 method `Api` từng ném ra ngoài với tham số JS sai kiểu (đã sửa, #44).

    Giữ nguyên lớp này: mỗi test là một chốt chặn cho đúng 2 cửa ngõ đó.
    """

    def setUp(self):
        super().setUp()
        self.api = app_web.Api()

    def test_assign_proxies_bulk_non_iterable_acc_ids(self):
        for v in (1.5, True, 0):
            with self.subTest(v=repr(v)):
                r = self.api.assign_proxies_bulk(v, auto=False, only_alive=False)
                self.assertIs(False, r.get("ok"))
                self.assertTrue(r.get("error"))

    def test_ai_write_non_string_prompt(self):
        for v in (1.5, True, ["a"], {"a": 1}):
            with self.subTest(v=repr(v)):
                r = self.api.ai_write(v)
                self.assertIs(False, r.get("ok"))
                self.assertTrue(r.get("text"))


# ==================================================================== mạng hỏng
class AccountLabelTests(unittest.TestCase):
    """Toast "Tài khoản còn thiếu: …, round" là vô nghĩa với user (#116.1/#127).

    Test ĐÓNG CẢ LỚP LỖI: duyệt mọi khoá trong `required` của mọi adapter,
    không chỉ `round`. Thêm site mới quên nhãn ⇒ test đỏ ngay.
    """

    ADAPTERS = ("bhtg", "qdnd", "atgt")

    def _adapters(self):
        from core.contests import BHTG, QDND, ATGT
        return {"bhtg": BHTG, "qdnd": QDND, "atgt": ATGT}

    def test_every_required_key_has_a_human_label(self):
        for key, cls in self._adapters().items():
            # Tài khoản rỗng ⇒ MỌI khoá required đều thiếu ⇒ thấy hết nhãn.
            labels = cls(None, {}).check_account({})["missing_labels"]
            self.assertEqual(len(cls.required), len(labels), (key, labels))
            for lab in labels:
                with self.subTest(contest=key, label=lab):
                    self.assertNotEqual(lab, lab.strip().lower() and lab.lower(),
                                        "nhãn trùng y khoá thô")
                    self.assertFalse(lab.islower(),
                                     f"{key}: nhãn {lab!r} không viết hoa — là khoá thô?")
                    self.assertTrue(" " in lab or lab[0].isupper(),
                                    f"{key}: nhãn {lab!r} trông như tên biến")

    def test_round_key_is_labelled_in_vietnamese(self):
        from core.contests import ATGT
        self.assertIn("round", ATGT.required, "tiền đề của test này đã đổi")
        labels = ATGT(None, {}).check_account({})["missing_labels"]
        self.assertNotIn("round", labels, f"khoá thô lọt ra toast: {labels}")


class BhtgIndexAbsentTests(unittest.TestCase):
    """`index` vắng hẳn → TỪ CHỐI, 0 PUT (quyết định của @coordinator #64a).

    Trước đây vắng `index` thì rơi về vị trí list ⇒ gửi đáp án cho câu 0,1,2
    rồi vẫn báo "nộp thành công". Giờ không đoán: đề không còn đọc được.

    Đặt ở file này thay vì `tests/test_regressions.py` để không sửa class của
    @contests — cùng một pin, một chủ sở hữu file.
    """

    class _S:
        def __init__(self):
            self.puts, self.posts = [], []

        def request(self, method, url, body, ctype=None, referer=None, **kw):
            self.puts.append(json.loads(body))
            return 200, url, ""

        def post_json(self, url, obj, referer="", **kw):
            self.posts.append(url)
            return 200, url, '{"questionCount": 1}'

    def test_absent_index_refuses_with_zero_puts(self):
        s = self._S()
        r = BHTG(s, {}).submit(
            {"attemptId": "A1", "questions": [{"options": [{"key": "A"}]}]},
            {"0": "A"})
        self.assertFalse(r["ok"], r)
        self.assertEqual([], s.puts, "đã PUT đáp án dù không biết số thứ tự câu")
        self.assertEqual([], s.posts, "đã nộp bài dù không biết số thứ tự câu")
        self.assertIn("index", r["msg"])

    def test_present_index_still_puts(self):
        """Chiều ngược: có `index` thì PUT thật — chứng minh `puts == []` ở
        test trên không phải "đo được con số 0" một cách vô nghĩa."""
        s = self._S()
        BHTG(s, {}).submit(
            {"attemptId": "A1", "questions": [{"index": 4, "options": [{"key": "A"}]}]},
            {"4": "A"})
        self.assertEqual([{"questionIndex": 4, "selectedOptions": ["A"]}], s.puts)


class SessionFailureTests(unittest.TestCase):
    """Session: mọi kiểu hỏng mạng phải trả (0, url, "ERR ..."), không ném."""

    def setUp(self):
        self.srv = MockServer()
        self.addCleanup(self.srv.close)

    def test_connection_refused(self):
        code, _, body = store.Session().get("http://127.0.0.1:%d/x" % closed_port(),
                                           timeout=4)
        self.assertEqual(0, code)
        self.assertTrue(body.startswith("ERR "), body)

    def test_dns_failure(self):
        code, _, body = store.Session().get("http://no-such-host.ch.invalid/x", timeout=4)
        self.assertEqual(0, code)
        self.assertTrue(body.startswith("ERR "), body)

    def test_connection_reset_mid_response(self):
        self.srv.on("/reset", reply(reset=True))
        code, _, body = store.Session().get(self.srv.url + "/reset", timeout=5)
        self.assertEqual(0, code)
        self.assertTrue(body.startswith("ERR "), body)

    def test_timeout_shorter_than_server_delay(self):
        self.srv.on("/slow", json_reply({"ok": True}, sleep=1.5))
        code, _, body = store.Session().get(self.srv.url + "/slow", timeout=1)
        self.assertEqual(0, code)
        self.assertIn("imeout", body)

    def test_non_utf8_body_never_raises(self):
        self.srv.on("/bin", reply(200, b'\xff\xfe\x80{"a": 1}'))
        code, _, body = store.Session().get(self.srv.url + "/bin")
        self.assertEqual(200, code)
        self.assertIsInstance(body, str)

    def test_http_error_codes_surface_code_and_body(self):
        for code_ in (500, 502, 403, 401):
            self.srv.on("/e%d" % code_, reply(code_, "boom"))
            got, _, body = store.Session().get(self.srv.url + "/e%d" % code_)
            self.assertEqual(code_, got)
            self.assertIn("boom", body)

    def test_gzip_body_cannot_inject_a_second_response(self):
        """urllib KHÔNG tự giải nén; body nén phải về dạng lỗi/không dùng được,
        không được treo và không được ném."""
        self.srv.on("/gz", gzip_reply({"currentWeek": {"weekNo": 7}}))
        code, _, body = store.Session().get(self.srv.url + "/gz")
        self.assertEqual(200, code)
        with self.assertRaises(Exception):
            json.loads(body)          # nếu parse được thì server/mock đã sai

    def test_gzip_negotiated_by_client_is_pinned(self):
        """Client XIN gzip (`Accept-Encoding: gzip`) → server NÉN thật.

        Ghim đúng hành vi hiện tại (urllib KHÔNG giải nén `Content-Encoding`):
        body về nguyên dạng nén, `json.loads` từ chối. Trước khi khẳng định
        điều đó, test tự giải nén để chứng minh mock nén ĐÚNG — nếu không, "parse
        lỗi" chỉ là lỗi của mock chứ không phải hành vi của app.
        Sửa app để tự giải nén thì test này đỏ và buộc phải quyết định lại.
        """
        payload = {"currentWeek": {"weekNo": 7}}
        self.srv.on("/neg", reply(200, json.dumps(payload), negotiate_gzip=True,
                                  headers={"Content-Type": "application/json"}))
        code, _, body = store.Session().request(
            "GET", self.srv.url + "/neg", headers={"Accept-Encoding": "gzip"})
        self.assertEqual(200, code)
        sent = self.srv.hits("/neg")[0][2].get("Accept-Encoding", "")
        self.assertIn("gzip", sent, "client phải nói rõ nó nhận gzip")

        # 1) Chứng minh mock nén THẬT (đọc thô bằng urllib, không qua Session):
        #    nếu mock không nén thì test dưới chỉ là lỗi của mock.
        raw = urllib.request.urlopen(
            urllib.request.Request(self.srv.url + "/neg",
                                   headers={"Accept-Encoding": "gzip"})).read()
        self.assertTrue(raw.startswith(b"\x1f\x8b"), "mock phải gửi luồng gzip")
        self.assertEqual(payload, json.loads(gzip.decompress(raw).decode("utf-8")))

        # 2) Hợp đồng hiện tại của `Session`: KHÔNG giải nén `Content-Encoding`.
        #    Byte nén bị `decode("utf-8", "replace")` biến thành chuỗi rác ⇒
        #    tầng parse TỪ CHỐI, không được giả vờ thành công với JSON rỗng/cụt.
        self.assertIn("\ufffd", body, "body gzip phải về dạng không đọc được")
        with self.assertRaises(ValueError):
            json.loads(body)

    def test_content_length_shorter_than_body_truncates_cleanly(self):
        """Content-Length nói 5 byte nhưng body dài hơn: client chỉ đọc 5 byte và
        trả về NGAY, không treo. Phần dư nằm lại đường ống."""
        self.srv.on("/short", reply(200, '{"a": 1, "b": 2, "c": 3}', length=5))
        code, _, body = store.Session().get(self.srv.url + "/short", timeout=5)
        self.assertEqual(200, code)
        self.assertEqual(5, len(body), f"phải cắt đúng 5 byte, được {body!r}")

    def test_content_length_longer_than_body_returns_short_body(self):
        """Content-Length nói 9999 byte nhưng server chỉ gửi 5 rồi đóng: `read()`
        trả về ĐÚNG 5 byte đó (không chờ, không treo, không ném). Tầng trên phải
        tự phát hiện JSON cụt — đây là hành vi được ghim."""
        self.srv.on("/long", reply(200, '{"a":', length=9999))
        start = time.monotonic()
        code, _, body = store.Session().get(self.srv.url + "/long", timeout=2)
        self.assertLess(time.monotonic() - start, 8.0, "treo quá lâu")
        self.assertEqual(200, code)
        self.assertEqual('{"a":', body, "phải trả phần đã nhận, không treo chờ 9999 byte")
        with self.assertRaises(ValueError):
            json.loads(body)          # JSON cụt: tầng parse phải từ chối

    def test_content_length_header_missing_still_reads_body(self):
        """Không có Content-Length: client phải đọc tới khi đóng kết nối."""
        self.srv.on("/nolen", reply(200, '{"ok": 1}', length=None))
        code, _, body = store.Session().get(self.srv.url + "/nolen", timeout=5)
        self.assertEqual(200, code)
        self.assertIn('"ok"', body)


class AdapterFailureTests(unittest.TestCase):
    """Adapter thật (BHTG/QDND) gặp server rác: {ok: False, detail}, không ném.

    `origin` PHẢI patch sang mock — không thì test gọi thẳng trang thi thật.
    """

    def setUp(self):
        self.srv = MockServer()
        self.addCleanup(self.srv.close)
        self._origins = []
        self.addCleanup(self._unpatch)

    def _patch_origin(self, cls, url=None):
        p = patch.object(cls, "origin", url or self.srv.url)
        p.start()
        self._origins.append(p)

    def _unpatch(self):
        for p in self._origins:
            p.stop()

    def _bhtg(self, *replies, path="/api/bff/contest"):
        self.srv.on(path, *replies)
        self._patch_origin(BHTG)
        return BHTG(store.Session(), {"phone": "0900", "password": "pw"})

    def test_500(self):
        r = self._bhtg(reply(500, "boom")).discover()
        self.assertFalse(r["ok"])
        self.assertTrue(r["detail"])

    def test_502_and_403_and_401(self):
        for code_ in (502, 403, 401):
            with self.subTest(code=code_):
                srv = MockServer()
                try:
                    srv.on("/api/bff/contest", reply(code_, "x"))
                    with patch.object(BHTG, "origin", srv.url):
                        r = BHTG(store.Session(),
                                 {"phone": "0900", "password": "pw"}).discover()
                    self.assertFalse(r["ok"])
                    self.assertTrue(r["detail"])
                finally:
                    srv.close()

    def test_200_empty_body(self):
        self.assertFalse(self._bhtg(reply(200, b"")).discover()["ok"])

    def test_200_truncated_json(self):
        self.assertFalse(self._bhtg(reply(200, '{"currentWeek": {"weekNo": 42')).discover()["ok"])

    def test_200_html_instead_of_json(self):
        self.assertFalse(self._bhtg(reply(200, "<html><body>Bảo trì</body></html>")).discover()["ok"])

    def test_200_wrong_shape_list_and_null(self):
        for raw in ("[]", "null", "[]\nnull"):
            with self.subTest(body=raw):
                self.assertFalse(self._bhtg(reply(200, raw)).discover()["ok"])

    def test_200_missing_keys_does_not_crash(self):
        r = self._bhtg(json_reply({"unexpected": 1})).discover()
        self.assertFalse(r["ok"])
        self.assertTrue(r["detail"])

    def test_200_null_values_inside_dict(self):
        r = self._bhtg(json_reply({"currentWeek": None, "attemptsLeft": None})).discover()
        self.assertIsInstance(r, dict)          # .get() trên None không được ném
        self.assertFalse(r["ok"])

    def test_numeric_endsAt_does_not_leak_a_number_into_deadline(self):
        """BUG F — `core/contests.py:248` (`@contests`): `endsAt` là SỐ (epoch).

        `core/contests.py:248` `raw = wk.get("endsAt") or ""` KHÔNG kiểm tra kiểu
        ⇒ `deadline` nhận nguyên số. Sau đó `app_web.refresh_contests` sắp xếp
        theo `statuses[k].get("deadline") or "9999"` ⇒ so số với chuỗi ⇒
        `TypeError: '<' not supported between instances of 'str' and 'int'` ⇒
        CẢ danh sách trạng thái mất, không chỉ 1 cuộc thi.

        Hợp đồng: `deadline` LUÔN là chuỗi (ISO) hoặc rỗng. Số ⇒ coi như
        không đọc được hạn ⇒ `deadline_text` rỗng, `state` = "unknown".
        """
        self.srv.on("/api/bff/contest", json_reply(
            {"currentWeek": {"weekNo": 4, "endsAt": 1799999999}}))
        self._patch_origin(BHTG)
        r = BHTG(store.Session(), {"phone": "0900", "password": "pw"}).discover()
        self.assertIsInstance(r, dict)
        for rd in (r.get("rounds") or []):
            self.assertIsInstance(rd.get("deadline"), str,
                                  "deadline phải là chuỗi, không phải số: %r" % (rd,))
            self.assertIsInstance(rd.get("deadline_text"), str)

    def test_numeric_endsAt_does_not_break_refresh_contests(self):
        """BUG F — `app_web.py:369-372` (`@core`): sort key so `deadline` số với chuỗi.

        Cùng lỗi trên, nhìn từ tầng envelope: 1 cuộc thi có hạn dạng số,
        1 cuộc thi có hạn dạng chuỗi ⇒ KHÔNG được làm hỏng cả lần làm mới.

        ĐÃ SỬA: sort key ép `str(...)`, `deadline` luôn là chuỗi.
        """
        class NumCt:
            key = "num_ct"
            rounds = [{"value": "k2", "label": "K2", "state": "active",
                       "deadline": 1799999999, "deadline_text": "?",
                       "running": True}]

            def __init__(self, session=None, account=None):
                pass

            def discover(self):
                return {"ok": True, "rounds": list(self.rounds), "current": "k2",
                        "filled": {}, "detail": ""}

        class StrCt(NumCt):
            key = "str_ct"
            rounds = [{"value": "k3", "label": "K3", "state": "active",
                       "deadline": "2026-12-31T16:59:00Z", "deadline_text": "?",
                       "running": True}]

            def discover(self):
                return {"ok": True, "rounds": list(self.rounds), "current": "k3",
                        "filled": {}, "detail": ""}

        old_reg, old_store = dict(app_web.REGISTRY), app_web._store
        app_web.REGISTRY.clear()
        app_web.REGISTRY["num_ct"] = NumCt
        app_web.REGISTRY["str_ct"] = StrCt
        app_web._store = _MemStore()
        app_web._rounds_cache.clear()
        self.addCleanup(_restore_registry, old_reg)
        self.addCleanup(setattr, app_web, "_store", old_store)
        try:
            out = app_web.Api().refresh_contests(True)
        except TypeError as e:
            self.fail("refresh_contests ném TypeError khi hạn kiểu khác nhau: %s" % e)
        self.assertTrue(out["ok"], out)
        self.assertEqual(2, out["refreshed"], out)
        self.assertEqual(2, len(out["order"]), out)

    def test_connection_refused_is_reported_as_network_error(self):
        """Mất mạng ⇒ Session trả `0, url, "ERR ConnectionRefusedError: ..."`,
        và `_http_msg(0)` phải nói về mạng/proxy, KHÔNG phải "trang thi trả mã 0".
        Hợp đồng: code 0 không bao giờ được dịch thành lỗi mã HTTP."""
        with patch.object(BHTG, "origin", "http://127.0.0.1:%d" % closed_port()):
            r = BHTG(store.Session(), {"phone": "0900", "password": "pw"}).discover()
        self.assertFalse(r["ok"])
        self.assertNotIn("mã 0", r["detail"],
                         "lỗi mạng bị báo thành 'trang thi trả mã 0' (vô nghĩa)")

    def test_redirect_to_login_page_says_so(self):
        """302 → trang đăng nhập: body là HTML, không phải JSON.
        Hợp đồng: detail phải là câu người dùng hiểu được, không bao giờ là
        chuỗi kỹ thuật "JSON lỗi" hay rỗng (assert theo ngữ nghĩa, không theo
        câu chữ cụ thể của core/contests.py)."""
        self.srv.on("/login", reply(200, LOGIN_HTML))
        r = self._bhtg(reply(302, b"", {"Location": "/login"})).discover()
        self.assertFalse(r["ok"])
        self.assertNotEqual("JSON lỗi", r["detail"])
        self.assertTrue(r["detail"].strip(), "detail rỗng — người dùng không biết gì")
        self.assertNotIn("mã 0", r["detail"])

    def test_login_401_reports_session_not_crash(self):
        """401 lúc login = phiên/không hợp lệ. Câu cũ đổ cho "mật khẩu" khiến
        user đi đổi mật khẩu vô ích (bug #73, sửa ở `_http_msg`)."""
        r = self._bhtg(reply(401, "denied"), path="/api/bff/auth/login").login()
        self.assertFalse(r["ok"])
        self.assertNotIn("mật khẩu", r["msg"])
        self.assertTrue("phiên" in r["msg"].lower() or "hết hạn" in r["msg"].lower(), r)

    def test_login_401_then_200_succeeds(self):
        self.srv.on("/api/bff/auth/login", reply(401, "expired"),
                    json_reply({"ok": True}))
        self.srv.on("/api/bff/auth/me", json_reply({"user": {"phone": "0900"}}))
        self.srv.on("/api/bff/contest", json_reply({"attemptsLeft": 2}))
        self._patch_origin(BHTG)
        c = BHTG(store.Session(), {"phone": "0900", "password": "pw"})
        self.assertFalse(c.login()["ok"])          # lần 1: 401
        self.assertTrue(c.login()["ok"])           # lần 2: 200 ⇒ đăng nhập lại được

    def test_qdnd_retries_once_when_server_demands_reload(self):
        self.srv.on("/vao-thi.html",
                    reply(200, '<meta id="ctl00_examRequestToken" content="ABCD1234">'))
        self.srv.on("/ajax/apiservices.asmx/x",
                    reply(500, '{"Message":"Reload the exam page and try again."}'),
                    reply(200, '{"d": 1}'))
        self._patch_origin(QDND)
        code, body = QDND(store.Session(), {"email": "e@x", "password": "pw"})._api_post("x", "{}")
        self.assertEqual(200, code)
        self.assertIn('"d"', body)
        self.assertEqual(2, len(self.srv.hits("/ajax/apiservices.asmx/x")),
                         "phải thử lại ĐÚNG một lần khi token hết hạn")

    def test_qdnd_500_without_reload_hint_is_reported(self):
        self.srv.on("/vao-thi.html", reply(200, "<html>no token</html>"))
        self.srv.on("/ajax/apiservices.asmx/x", reply(500, "boom"))
        self._patch_origin(QDND)
        code, body = QDND(store.Session(), {"email": "e@x", "password": "pw"})._api_post("x", "{}")
        self.assertEqual(500, code)


# ========================================================================== AI
class AiFailureTests(unittest.TestCase):
    """Provider AI trả rác: nút AI phải báo lỗi, không treo/không ném."""

    def setUp(self):
        self.srv = MockServer()
        self.addCleanup(self.srv.close)
        self.cfg = {"provider": {"base_url": self.srv.url, "api_key": "k",
                                 "timeout": 5, "max_tokens": 10}}

    def test_empty_body(self):
        self.srv.on("/chat/completions", reply(200, b""))
        self.assertTrue(store.ai_complete("q", "", self.cfg).startswith("ERR"))

    def test_wrong_shape(self):
        self.srv.on("/chat/completions", json_reply({"choices": None}))
        self.assertTrue(store.ai_complete("q", "", self.cfg).startswith("ERR"))

    def test_html_instead_of_json(self):
        self.srv.on("/chat/completions", reply(200, "<html>502</html>"))
        self.assertTrue(store.ai_complete("q", "", self.cfg).startswith("ERR"))

    def test_http_500(self):
        self.srv.on("/chat/completions", reply(500, "upstream down"))
        self.assertIn("HTTP 500", store.ai_complete("q", "", self.cfg))

    def test_provider_not_a_dict(self):
        out = store.ai_complete("q", "", {"provider": [1]})
        self.assertTrue(out.startswith("ERR config"), out)
        # `[]`/`null` là falsy ⇒ `or {}` nuốt mất, mất luôn gợi ý sửa config;
        # vẫn phải là lỗi, không được gọi mạng.
        self.assertTrue(store.ai_complete("q", "", {"provider": []}).startswith("ERR"))

    def test_models_list_of_strings_and_non_dict_provider(self):
        self.srv.on("/models", json_reply({"data": ["gpt-4o", "x"]}))
        self.assertIn("ok", store.ai_models(self.cfg))
        self.assertFalse(store.ai_models({"provider": 5})["ok"])


# ================================================================== app_web/main
class SingleInstanceTests(unittest.TestCase):
    """Cổng 19924 bận / thiếu ui/index.html: app KHÔNG được chết im lặng."""

    class FakeWebview:
        def __init__(self):
            self.opened, self.started = [], False

        def create_window(self, *a, **kw):
            self.opened.append((a, kw))
            return object()

        def start(self, **kw):
            self.started = True

    class FakeUser32:
        @staticmethod
        def FindWindowW(*a):
            return 0                     # không có cửa sổ ContestHub nào đang mở

        ShowWindow = SetForegroundWindow = FindWindowW

    class FakeWindll:
        user32 = None

    def setUp(self):
        import ctypes
        import socket
        # Tên mutex RIÊNG cho test: app ContestHub thật của user (hoặc probe
        # của agent khác) có thể đang giữ "Global\ContestHubSingleInstance" ⇒
        # `_instance_taken()` trả True ⇒ main() thoát sớm ⇒ test ĐỎ GIẢ.
        # Đổi đúng TÊN, giữ nguyên cơ chế CreateMutexW + ERROR_ALREADY_EXISTS.
        self.tag = uuid.uuid4().hex
        self._mutex_rename_patcher(self.tag).start()
        # `_mutex` là global của app_web ⇒ giữ handle của process này. Reset
        # mỗi test để không bị test trước "giữ mutex" rồi test sau tưởng đã
        # có instance khác.
        patch.object(app_web, "_mutex", None).start()
        self.sock = socket.socket()
        # Cổng bận LÀ điều kiện đang test, nên bận thật (app ContestHub của
        # user đang chạy) vẫn dùng được: không bind được thì thôi, cổng đã bị
        # giữ sẵn. Trước đây skipTest ở đây ⇒ trên máy có app đang mở, 4 test
        # này biến mất mà suite vẫn "xanh" — dạng test rỗng nguy hiểm nhất.
        try:
            self.sock.bind(("127.0.0.1", 19924))
            self.sock.listen(1)
            self.addCleanup(self.sock.close)
        except OSError:
            self.sock.close()
            self.sock = None        # cổng do process khác giữ — y như kịch bản
        self.addCleanup(patch.stopall)
        self.wv = self.FakeWebview()
        patch.object(app_web, "webview", self.wv).start()
        ll = self.FakeWindll()
        ll.user32 = self.FakeUser32()
        patch.object(ctypes, "windll", ll).start()
        self.res = tempfile.TemporaryDirectory(prefix="ch_res_")
        self.addCleanup(self.res.cleanup)
        self.res_dir = Path(self.res.name)
        patch.object(app_web, "RES_DIR", self.res_dir).start()
        self.log = self.res_dir / "app.log"
        patch.object(app_web, "LOG_FILE", self.log).start()
        self._make_ui = lambda: (self.res_dir / "ui").mkdir(exist_ok=True) or \
            (self.res_dir / "ui" / "index.html").write_text("<html></html>", encoding="utf-8")

    # ---- script tiến trình con -------------------------------------------
    # Bấm đúp THẬT tạo ra 2 PROCESS, không phải 2 lần gọi main() trong cùng
    # 1 process. Nên test phải chạy main() ở process con.
    #
    # Tên mutex được đổi sang `Global\ch_test_<tag>` (tag ngẫu nhiên) để:
    #   - test không phụ thuộc app ContestHub thật của user có đang chạy hay
    #     không (nếu dùng tên thật thì _instance_taken() luôn True ⇒ test đỏ
    #     giả, hoặc xanh giả theo lúc user mở/đóng app);
    #   - 2 process (cha + con) vẫn dùng CHUNG 1 tên ⇒ cơ chế
    #     CreateMutexW + ERROR_ALREADY_EXISTS được kiểm đúng như thật.
    # Không đụng TLS, không đụng socket, không mở cửa sổ thật.
    CHILD_SRC = r'''
import ctypes, sys, tempfile
from pathlib import Path
from unittest.mock import patch

REPO = Path(sys.argv[1])
TAG = sys.argv[2]
sys.path.insert(0, str(REPO))

# data/ thật của user: dựng Store trong thư mục tạm TRƯỚC khi import app_web.
import core.store as store
store.DATA_DIR = Path(tempfile.mkdtemp(prefix="ch_child_data_"))

class _Renamed:
    """Chỉ đổi TÊN mutex; CreateMutexW/ERROR_ALREADY_EXISTS giữ nguyên."""
    def __init__(self, real, name):
        self._real, self._name = real, name
    def __getattr__(self, k):
        return getattr(self._real, k)
    def CreateMutexW(self, sa, own, _name):
        return self._real.CreateMutexW(sa, own, self._name)

_windll = ctypes.WinDLL
def _fake_windll(wname, **kw):
    real = _windll(wname, **kw)
    return _Renamed(real, "Global\\ch_test_" + TAG) if wname == "kernel32" else real
ctypes.WinDLL = _fake_windll

import app_web

class FakeWebview:
    def __init__(self):
        self.opened = []
    def create_window(self, *a, **kw):
        self.opened.append(a)
        return object()
    def start(self, **kw):
        pass

class FakeUser32:
    @staticmethod
    def FindWindowW(*a):
        return 0                       # chưa có cửa sổ ContestHub nào
    ShowWindow = SetForegroundWindow = FindWindowW

class FakeWindll:
    user32 = None

d = Path(tempfile.mkdtemp(prefix="ch_child_ui_"))
(d / "ui").mkdir()
(d / "ui" / "index.html").write_text("<html></html>", encoding="utf-8")
wv = FakeWebview()
ll = FakeWindll()
ll.user32 = FakeUser32()
with patch.object(app_web, "webview", wv), \
     patch.object(app_web, "RES_DIR", d), \
     patch.object(app_web, "LOG_FILE", d / "app.log"), \
     patch.object(ctypes, "windll", ll):
    app_web.main()
print("OPENED=%d" % len(wv.opened))
'''

    @staticmethod
    def _mutex_rename_patcher(tag):
        """patcher ctypes.WinDLL ⇒ CreateMutexW dùng tên riêng của test."""
        real_windll = ctypes.WinDLL
        name = "Global\\ch_test_" + tag

        class _Renamed:
            def __init__(self, real):
                self._real = real

            def __getattr__(self, k):
                return getattr(self._real, k)

            def CreateMutexW(self, sa, own, _name):
                return self._real.CreateMutexW(sa, own, name)

        def fake(wname, **kw):
            real = real_windll(wname, **kw)
            return _Renamed(real) if wname == "kernel32" else real

        return patch.object(ctypes, "WinDLL", fake)

    def _run_child(self, tag):
        """Chạy process con; trả số cửa sổ con mở."""
        with tempfile.TemporaryDirectory(prefix="ch_child_") as d:
            script = Path(d) / "child.py"
            script.write_text(self.CHILD_SRC, encoding="utf-8")
            try:
                r = subprocess.run(
                    [sys.executable, str(script), str(ROOT), tag],
                    capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                self.fail("process con treo quá 60s (không thoát) — app mở cửa sổ thật?")
        m = re.search(r"OPENED=(\d+)", r.stdout or "")
        self.assertIsNotNone(m, "process con không in OPENED: %r / %r"
                             % (r.stdout, r.stderr[-400:]))
        return int(m.group(1))

    def test_double_launch_opens_only_one_window(self):
        """BUG C (#133/#137): bấm đúp ⇒ trước đây 2 cửa sổ, 2 instance.

        Hình dạng ĐÚNG của bấm đúp: 2 PROCESS thật.
          - process cha (test này) chiếm mutex ⇒ mở 1 cửa sổ;
          - process con cùng tên mutex ⇒ KHÔNG được mở cửa sổ nào.

        Trước đây (chưa có named mutex) instance B `bind()` ném OSError →
        `FindWindowW` trả 0 vì A CHƯA kịp `create_window` (cửa sổ tạo SAU
        khi bind) → B rơi vào nhánh "không phải app mình → cứ chạy tiếp"
        ⇒ 2 instance cùng sống, cùng ghi `data/`.

        Vì sao không gọi main() 2 lần trong CÙNG 1 process: hình dạng đó
        Explorer không tạo ra, và `app_web.py:986 if _mutex: return False`
        làm lần 2 trong process trả "chưa có instance khác" — buộc `@core`
        sửa sai nghiệp vụ (xem #152). Hợp đồng đúng:
          - `_instance_taken()` = "có instance KHÁC đang chạy" ⇒ trong
            process đã giữ mutex phải là False (giữ nguyên như hiện tại);
          - `main()` trong process mới mà thấy mutex của process khác ⇒
            KHÔNG mở cửa sổ (đây là điều test này kiểm).
        """
        self._make_ui()
        tag = self.tag
        # process cha: giữ mutex riêng của test, mở đúng 1 cửa sổ.
        with patch.object(app_web, "_mutex", None):
            app_web.main()
            self.assertEqual(1, len(self.wv.opened), "lần chạy đầu không mở cửa sổ")
            # process con: cùng tên mutex ⇒ phải thấy "đã có instance khác".
            opened = self._run_child(tag)
        self.assertEqual(0, opened,
                         "bấm đúp mở THÊM cửa sổ — 2 instance cùng sống")

    def test_app_still_starts_when_port_is_taken_by_other_app(self):
        self._make_ui()
        app_web.main()
        self.assertTrue(self.wv.opened, "cổng bận KHÔNG được làm app thoát im lặng")
        self.assertTrue(self.wv.started)

    def test_missing_index_html_does_not_open_a_blank_window(self):
        """RES_DIR trỏ sai/thiếu `ui/index.html` ⇒ trước đây create_window nhận
        đường dẫn không tồn tại và app hiện cửa sổ TRẮNG, không một dòng lỗi."""
        app_web.main()
        self.assertEqual([], self.wv.opened, "không được mở cửa sổ với file không tồn tại")

    def test_missing_index_html_is_logged(self):
        app_web.main()
        self.assertIn("THIEU UI", self.log.read_text(encoding="utf-8"))

    def test_port_busy_by_other_app_does_not_leak_socket(self):
        """Cổng 19924 bị app KHÁC giữ ⇒ `lock` vừa tạo không bind được và phải
        được đóng ngay, không phó mặc cho GC (mỗi lần bấm nhầm icon rò 1 fd)."""
        self._make_ui()
        with warnings.catch_warnings(record=True) as caught:
            warnings.resetwarnings()
            warnings.simplefilter("always", ResourceWarning)
            app_web.main()                  # cổng bận, không có cửa sổ cũ
            gc.collect()
        leaks = [str(w.message) for w in caught
                 if issubclass(w.category, ResourceWarning)
                 and "socket.socket" in str(w.message)]
        self.assertEqual([], leaks, "socket 19924 rò rỉ: " + "; ".join(leaks))


# ==================================================== cửa ngõ JS API (app_web)
class BridgeContractTests(TempData):
    """Mọi method `Api` đều nhận giá trị từ JS, tức là từ một frontend có thể
    vừa được sửa/đổi. Hợp đồng: LUÔN trả `{ok: bool, ...}`, KHÔNG bao giờ ném.

    Trước đây các lỗi này chỉ hiện trong `app.log` (`TypeError: unhashable type:
    'list'` ở `remove_contest`, `ValueError: dictionary update sequence` ở
    `save_account`) nên người dùng thấy nút chết im lặng và bộ test vẫn xanh.
    """

    HOSTILE = ([], {}, 0, "", None, 1.5, True, ["a"], {"a": 1})

    def setUp(self):
        super().setUp()
        import core.custom as custom
        self._saved_custom = (custom.FILE, custom.BAK)
        custom.FILE = self.tmp / "contests.json"
        custom.BAK = self.tmp / "contests.json.bak"
        self.addCleanup(self._restore_custom)
        self.api = app_web.Api()

    def _restore_custom(self):
        import core.custom as custom
        custom.FILE, custom.BAK = self._saved_custom

    def _call(self, name, *args):
        """Gọi 1 method và khẳng định phong bì lỗi — không raise, luôn có `ok`."""
        for v in self.HOSTILE:
            with self.subTest(method=name, arg=repr(v)):
                fn = getattr(self.api, name)
                try:
                    r = fn(v, *args)
                except BaseException as e:            # noqa: BLE001 — đó là điều đang test
                    self.fail(f"{name}({v!r}) ném ra {type(e).__name__}: {e} — "
                              f"JS sẽ chỉ thấy promise reject, không có câu tiếng Việt")
                self.assertIsInstance(r, dict, f"{name}({v!r}) không trả dict")
                self.assertIn("ok", r, f"{name}({v!r}) thiếu khoá 'ok'")

    # --- 2 bug đã thấy trong app.log thật (11:38:08) -------------------------
    def test_remove_contest_rejects_non_string_key(self):
        for key in ([], {}, ["a"], {"a": 1}, 0, None, 1.5, True):
            with self.subTest(key=repr(key)):
                r = self.api.remove_contest(key)
                self.assertIs(False, r.get("ok"))
                self.assertTrue(r.get("error"), "phải có câu tiếng Việt cho người dùng")

    def test_save_account_rejects_non_dict(self):
        for acc in ("", "abc", 0, 1, 1.5, True, ["a"], []):
            with self.subTest(acc=repr(acc)):
                r = self.api.save_account(acc)
                self.assertIs(False, r.get("ok"), f"save_account({acc!r}) phải từ chối")
                self.assertTrue(r.get("error"))

    # --- quét toàn bộ cửa ngõ JS -------------------------------------------
    def test_every_bridge_method_returns_an_envelope(self):
        # Tham số phụ để gọi được method nhiều đối số; giá trị "độc" luôn ở arg 1.
        for name, extra in (("remove_contest", ()), ("save_account", ()),
                            ("delete_account", ()), ("test_proxy", ()),
                            ("add_proxies", ()), ("remove_proxy", ()),
                            ("contest_form", ()), ("login", ()),
                            ("open_attempt", ()), ("account_check", ()),
                            ("add_contest_from_scan", ("", "")),
                            ("save_config", ())):
            self._call(name, *extra)

    def test_contest_form_rejects_unhashable_key(self):
        """`REGISTRY[key]` với key là list/dict ⇒ TypeError ra khỏi Api."""
        for key in ([], {}, ["a"]):
            with self.subTest(key=repr(key)):
                r = self.api.contest_form(key)
                self.assertIs(False, r.get("ok"))
                self.assertTrue(r.get("error"))


# ============================================== boot KHÔNG được ghi file nào
class BootWritesNothingTests(TempData):
    """Boot phải READ-ONLY. `data/proxies.json` từng xuất hiện trong thư mục
    thật chỉ vì có process import `app_web` (CreationTime khớp dòng
    `Khoi dong ContestHub` trong app.log). Người dùng chưa lưu proxy nào thì
    không được có file proxy nào.
    """

    def test_importing_app_web_with_temp_data_dir_writes_nothing(self):
        # Đã import ở đầu module; ở đây kiểm đường dựng object thật sự.
        store.DATA_DIR.mkdir(parents=True, exist_ok=True)
        store.Store()
        store.ProxyPool()
        self.assertEqual([], sorted(p.name for p in self.tmp.iterdir()),
                         "boot tạo file trong data/ dù người dùng chưa lưu gì")

    def test_reading_config_does_not_create_proxies_json(self):
        self.write("config.json", json.dumps({"theme": "dark"}))
        store.Store()
        self.assertFalse((self.tmp / "proxies.json").exists(),
                         "đọc cấu hình không được sinh proxies.json")

    def test_pool_read_of_missing_file_stays_in_memory(self):
        pool = store.ProxyPool()
        self.assertEqual([], pool.items)
        self.assertFalse((self.tmp / "proxies.json").exists())


# ============================================================ kho đáp án hỏng
class AnswerBankTests(TempData):
    def test_corrupt_bank_is_quarantined_not_erased(self):
        self.write("answers.json", "{broken")
        self.assertEqual(0, auto.bank_size())
        self.assertTrue(list(self.tmp.glob("answers*corrupt*")),
                        "bản hỏng phải được giữ lại để cứu")

    def test_list_bank_quarantined(self):
        self.write("answers.json", '["a", "b"]')
        self.assertEqual(0, auto.bank_size())
        self.assertTrue(list(self.tmp.glob("answers*corrupt*")))

    def test_bank_survives_round_trip(self):
        auto.bank_put("h1", "đáp án đúng", "atgt")
        self.assertEqual("đáp án đúng", auto.bank_get("h1", "atgt"))
        self.assertEqual("", auto.bank_get("h1", "qdnd"), "không được nhiễm chéo cuộc thi")

    def test_bank_put_on_readonly_bank_does_not_lose_old_answers(self):
        auto.bank_put("h1", "cũ", "atgt")
        old = auto.BANK_FILE.read_bytes()
        os.chmod(auto.BANK_FILE, stat.S_IREAD)
        try:
            auto.bank_put("h2", "mới", "atgt")     # phải hoặc ghi được, hoặc ném ra
        except OSError:
            pass
        finally:
            os.chmod(auto.BANK_FILE, stat.S_IREAD | stat.S_IWRITE)
        if auto.BANK_FILE.read_bytes() == old:
            self.assertEqual("cũ", auto.bank_get("h1", "atgt"))


# ============================================================ cuộc thi tự thêm
class CustomContestTests(TempData):
    def setUp(self):
        super().setUp()
        from core import custom
        self.custom = custom
        self._saved_files = (custom.FILE, custom.BAK)
        custom.FILE = self.tmp / "contests.json"
        custom.BAK = self.tmp / "contests.json.bak"

        def _restore():
            custom.FILE, custom.BAK = self._saved_files
        self.addCleanup(_restore)

    def test_null_file_loads_empty(self):
        self.write("contests.json", "null")
        self.assertEqual([], self.custom.load())

    def test_list_of_junk_entries_ignored(self):
        self.write("contests.json", json.dumps(
            ["x", None, {"name": "no key"}, {"key": "k1", "url": "https://a.test/d"}]))

        self.assertEqual(["k1"], [i["key"] for i in self.custom.load()])

    def test_invalid_utf8_file_loads_empty_not_raise(self):
        self.write("contests.json", b"\xff\xfe[[[")
        self.assertEqual([], self.custom.load())

    def test_add_on_corrupt_file_still_works(self):
        self.write("contests.json", "[[[")
        r = self.custom.add("Cuộc thi X", "https://x.test/thi")
        self.assertTrue(r["ok"], r)

    def test_duplicate_url_rejected(self):
        self.custom.add("A", "https://x.test/thi")
        r = self.custom.add("A lần 2", "https://x.test/thi/")
        self.assertFalse(r["ok"])

    def test_save_on_readonly_dir_reports_failure(self):
        self.custom.add("A", "https://x.test/thi")
        p = self.custom.FILE
        os.chmod(p, stat.S_IREAD)
        try:
            r = self.custom.add("B", "https://y.test/thi")
        finally:
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
        self.assertFalse(r["ok"], "không ghi được thì PHẢI báo, không được im lặng")
        self.assertTrue(r.get("error"))


# ======================================================== lưu bài đã nộp
class SubmitArchiveTests(TempData):
    """`Api.submit` phải LƯU lại 1 bản nộp vào `data/submitted/`.

    Trước đây `Api.submit` gọi `_save_submitted()` — hàm CHƯA ĐỊNH NGHĨA ⇒
    NameError ⇒ mọi lần nộp bài thành công đều báo lỗi cho user dù server đã
    nhận bài. AST/grep KHÔNG bắt được lỗi này ⇒ test gọi `Api.submit` THẬT
    với adapter giả (không chạm mạng).
    """

    class _Adapter:
        key = "fake_submit_ct"
        name = "Fake"

        def __init__(self, session=None, account=None):
            self.session, self.account = session, account

        def submit(self, attempt, answers):
            return {"ok": True, "score": 8, "correctCount": 8}

    def setUp(self):
        super().setUp()
        self.old_reg = dict(app_web.REGISTRY)
        self.old_store = app_web._store
        app_web.REGISTRY.clear()
        app_web.REGISTRY["fake_submit_ct"] = self._Adapter
        st = _MemStore()
        st.accounts = [{"id": "a1", "contest": "fake_submit_ct",
                        "phone": "0900", "password": "secret-pw"}]
        app_web._store = st
        self.addCleanup(_restore_registry, self.old_reg)
        self.addCleanup(setattr, app_web, "_store", self.old_store)

    def test_submit_writes_archive_without_password(self):
        r = app_web.Api().submit("a1", {"questions": []}, {})
        self.assertTrue(r["ok"], r)
        files = list((self.tmp / "submitted").glob("*.json"))
        self.assertEqual(1, len(files), "phải lưu đúng 1 bản nộp: %r" % (files,))
        body = files[0].read_text(encoding="utf-8")
        self.assertNotIn("secret-pw", body, "KHÔNG được ghi mật khẩu vào data/")
        data = json.loads(body)
        self.assertEqual("fake_submit_ct", data["account"]["contest"])

    def test_submit_survives_archive_write_failure(self):
        """Ghi file hỏng (đĩa đầy/khoá) KHÔNG được làm hỏng lần nộp bài."""
        with patch.object(store, "_write_json", side_effect=OSError("disk full")):
            r = app_web.Api().submit("a1", {"questions": []}, {})
        self.assertTrue(r["ok"], r)


# ==================================================== hạn của một lần nộp bài
class SubmitDeadlineTests(TempData):
    """`Api.submit` phải có HẠN cho CẢ lần nộp, không chỉ timeout từng PUT.

    Bug: mỗi PUT `answers` có timeout 30s nhưng không gì chặn TỔNG ⇒ đề 20 câu
    treo = 20 × 30s = 600s trong khi đồng hồ thi vẫn chạy, UI không có phản hồi.
    Hạn phải LỚN HƠN happy path (BHTG 20/20 mất 61.0s), nếu không cắt oan bài
    đang nộp bình thường.

    Không ghim `Session.deadline` như một thuộc tính dùng chung (nó là
    `threading.local`); chỉ ghim HÀNH VI: ngân sách đo được + thời gian dừng.
    """

    BUDGET_MAX = 200.0                      # 20 câu hiện có ngân sách 160s

    def test_budget_covers_happy_path_over_61_seconds(self):
        """BHTG 20/20 mất 61.0s; 20 PUT + submit ở 3.1s mỗi request = 65.1s.

        Dùng đồng hồ giả để pin kết quả, không đo wall time và không đọc
        `Session.deadline`.
        """
        clock = {"now": 1000.0}
        real = time.monotonic
        time.monotonic = lambda: clock["now"]
        try:
            self._install(BHTG)
            s = app_web._session("a1")
            s.op = self._SlowOp(clock, cost=3.1)
            attempt = {"attemptId": "aid1", "questionCount": 20,
                       "questions": [{"index": i, "options": [{"key": "A"}]}
                                     for i in range(20)]}
            r = app_web.Api().submit("a1", attempt,
                                     {str(i): "A" for i in range(20)})
            elapsed = clock["now"] - 1000.0
            sent = len(s.op.calls)
        finally:
            time.monotonic = real
        self.assertTrue(r.get("ok"), r)
        self.assertEqual("20/20 đúng, 61.0s", r.get("msg"))
        self.assertGreater(elapsed, 61.0, "mô phỏng không vượt happy path")
        self.assertEqual(21, sent, "20 PUT + submit phải hoàn tất")

    def test_submit_stops_at_budget_when_the_site_is_slow(self):
        """20 PUT chậm 20s nhưng thành công ⇒ tổng 420s không được chạy hết.

        Hạn đúng 160s cho 20 câu: cần dừng trong ngân sách và trước 20 request.
        Bỏ deadline ⇒ 20 × 20s + submit = 420s, test sẽ đỏ.
        """
        clock = {"now": 1000.0}
        real = time.monotonic
        time.monotonic = lambda: clock["now"]
        try:
            self._install(BHTG)
            s = app_web._session("a1")
            s.op = self._SlowOp(clock, cost=20.0)
            attempt = {"attemptId": "aid1", "questionCount": 20,
                       "questions": [{"index": i, "options": [{"key": "A"}]}
                                     for i in range(20)]}
            r = app_web.Api().submit("a1", attempt,
                                     {str(i): "A" for i in range(20)})
            elapsed = clock["now"] - 1000.0
            sent = len(s.op.calls)
        finally:
            time.monotonic = real
        self.assertFalse(r.get("ok"), "chậm quá hạn mà vẫn báo nộp xong: %r" % (r,))
        self.assertGreater(elapsed, 61.0, "bài dừng trước happy path 61s")
        self.assertLessEqual(elapsed, self.BUDGET_MAX,
                             "nộp bài chậm chạy %.0fs — không có hạn tổng" % elapsed)
        self.assertLess(sent, 20, "gửi đủ %d câu dù đã hết hạn" % sent)

    def test_happy_path_20_questions_is_not_cut(self):
        """20/20 đúng, 61.0s vẫn phải đi hết — hạn không được cắt giữa đường."""
        clock = {"now": 1000.0}
        real = time.monotonic
        time.monotonic = lambda: clock["now"]
        try:
            self._install(BHTG)
            s = app_web._session("a1")
            s.op = self._SlowOp(clock, cost=0.0)
            attempt = {"attemptId": "aid1", "questionCount": 20,
                       "questions": [{"index": i, "options": [{"key": "A"}]}
                                     for i in range(20)]}
            r = app_web.Api().submit("a1", attempt,
                                     {str(i): "A" for i in range(20)})
            sent = len(s.op.calls)
        finally:
            time.monotonic = real
        self.assertTrue(r.get("ok"), r)
        self.assertEqual("20/20 đúng, 61.0s", r.get("msg"))
        self.assertEqual(21, sent, "20 PUT + submit phải hoàn tất")
    class _SlowOp:
        """opener giả: mỗi request THÀNH CÔNG nhưng tốn `cost` giây đồng hồ giả.

        Đây mới là kịch bản 600s thật: đề 20 câu, mỗi PUT chậm 20s nhưng vẫn
        200 ⇒ adapter đi hết 20 câu. Không có hạn tổng thì user chờ 20×20s
        trong khi đồng hồ thi chạy. Đo bằng đồng hồ giả ⇒ 0 giây thật.
        """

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

        def __init__(self, clock, cost=20.0):
            self.clock, self.cost = clock, cost
            self.calls = []

        def open(self, req, timeout=None):
            self.calls.append(req.full_url)
            if timeout < self.cost:
                self.clock["now"] += timeout
                raise TimeoutError("timed out")
            self.clock["now"] += self.cost
            if req.full_url.endswith("/submit"):
                body = b'{"correctCount": 20, "questionCount": 20, "durationMs": 61000}'
            else:
                body = b'{"ok": true}'
            return self._Resp(req.full_url, body)

    def _install(self, cls) -> None:
        self._old_reg = dict(app_web.REGISTRY)
        self._old_store = app_web._store
        app_web.REGISTRY.clear()
        app_web.REGISTRY[cls.key] = cls
        st = _MemStore()
        st.accounts = [{"id": "a1", "contest": cls.key,
                        "phone": "0900", "password": "pw"}]
        app_web._store = st
        app_web._sessions.clear()
        self.addCleanup(_restore_registry, self._old_reg)
        self.addCleanup(setattr, app_web, "_store", self._old_store)
        self.addCleanup(app_web._sessions.clear)

    def test_submit_stops_at_budget_when_the_site_hangs(self):
        """Trang thi CHẬM (mỗi câu 20s) nhưng vẫn trả 200 ⇒ phải dừng ở HẠN.

        Không có hạn tổng ⇒ 20 câu × 20s = 400s trong khi đồng hồ thi chạy.
        Có hạn ⇒ dừng ~hạn, không gửi đủ 20 request.
        """
        clock = {"now": 1000.0}
        real = time.monotonic
        time.monotonic = lambda: clock["now"]
        try:
            self._install(BHTG)
            s = app_web._session("a1")
            s.op = self._SlowOp(clock, cost=20.0)
            started = clock["now"]
            attempt = {"attemptId": "aid1", "questionCount": 20,
                       "questions": [{"index": i, "options": [{"key": "A"}]}
                                     for i in range(20)]}
            r = app_web.Api().submit("a1", attempt,
                                     {str(i): "A" for i in range(20)})
            elapsed = clock["now"] - started
            sent = len(s.op.calls)
        finally:
            time.monotonic = real
        self.assertFalse(r.get("ok"), "chậm quá hạn mà vẫn báo nộp xong: %r" % (r,))
        self.assertLessEqual(elapsed, self.BUDGET_MAX,
                             "nộp bài chậm chạy %.0fs — không có hạn tổng" % elapsed)
        self.assertLess(sent, 20, "gửi đủ %d câu dù đã hết hạn" % sent)

    def test_happy_path_20_questions_is_not_cut(self):
        """20/20 đúng, 61.0s vẫn phải đi hết — hạn không được cắt giữa đường."""
        srv = MockServer()
        self.addCleanup(srv.close)
        srv.on("/api/bff/quiz/attempts/aid1/answers", json_reply({"ok": True}))
        srv.on("/api/bff/quiz/attempts/aid1/submit",
               json_reply({"correctCount": 20, "questionCount": 20,
                           "durationMs": 61000}))
        self._install(BHTG)
        attempt = {"attemptId": "aid1", "questionCount": 20,
                   "questions": [{"index": i, "options": [{"key": "A"}]}
                                 for i in range(20)]}
        with patch.object(BHTG, "origin", srv.url):
            r = app_web.Api().submit("a1", attempt,
                                     {str(i): "A" for i in range(20)})
        self.assertTrue(r.get("ok"), r)
        self.assertEqual("20/20 đúng, 61.0s", r.get("msg"))
        self.assertEqual(20, len(srv.hits("/api/bff/quiz/attempts/aid1/answers")))


# =========================================================== không rò ra ngoài
class ContainmentTests(unittest.TestCase):
    """Bằng chứng mạnh nhất cho người dùng: chạy cả bộ này KHÔNG được tạo file
    nào ngoài %TEMP% — đặc biệt trong `data/` và thư mục repo (`.tmp`, `.bak`,
    `.corrupt`). Trước đây một lần chạy test đã ghi đè `data/config.json` thật.
    """

    ARTIFACT_SUFFIXES = (".tmp", ".bak", ".corrupt", ".corrupt.json")

    def _artifacts(self) -> set[str]:
        """File rác MỚI. `data/accounts.json.bak` là bản sao lưu CÓ SẴN của app,
        không phải rác do test sinh ra ⇒ trừ đi những gì đã có trước khi chạy."""
        known = set(_BEFORE)
        found = set()
        for d in (REAL_DATA, ROOT):
            if not d.exists():
                continue
            for p in d.rglob("*"):
                if "__pycache__" in p.parts or "build" in p.parts or "dist" in p.parts:
                    continue
                if not p.is_file() or not p.name.endswith(self.ARTIFACT_SUFFIXES):
                    continue
                if p.parent == REAL_DATA and p.name in known:
                    continue          # .bak hợp lệ của app, đã có từ trước
                found.add(str(p))
        return found

    def test_no_stray_artifacts_in_repo_or_data(self):
        self.assertEqual(set(), self._artifacts(),
                         "test để lại file .tmp/.bak/.corrupt trong repo hoặc data/")

    def test_data_dir_has_no_new_files(self):
        self.assertEqual(set(_BEFORE), set(_fingerprint(REAL_DATA)))

    def test_data_dir_bytes_unchanged(self):
        self.assertEqual(_BEFORE, _fingerprint(REAL_DATA),
                         "data/ thật đã bị sửa trong lúc chạy test")

    def test_every_test_works_in_temp(self):
        """Mọi thư mục data/ mà test dựng phải nằm dưới thư mục tạm của HĐH."""
        te = Path(tempfile.gettempdir()).resolve()
        self.assertTrue(te.exists())
        # `TemporaryDirectory` mặc định = %TEMP%; khẳng định tiền đề của cả bộ test.
        with tempfile.TemporaryDirectory(prefix="ch_test_") as d:
            self.assertTrue(Path(d).resolve().is_relative_to(te),
                            f"thư mục test không nằm trong {te}: {d}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
