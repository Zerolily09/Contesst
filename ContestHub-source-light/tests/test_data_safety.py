# -*- coding: utf-8 -*-
"""An toàn dữ liệu thật: hỏng/đọc-lỗi `data/*.json` KHÔNG được phép xoá tài khoản.

Chạy:  python -m unittest tests.test_data_safety -v

Bug @core #97 / @coordinator #99,#101 — `core/store.py:82 _read_json` gộp hai
trường hợp khác hẳn nhau vào một `except Exception`:

  A. ĐỌC lỗi (`PermissionError`/`OSError` — process khác đang giữ file, đúng
     cảnh 2 ContestHub cùng trỏ một `data/`) ⇒ phải trả fallback, KHÔNG được
     quarantine. Đổi tên file TỐT thành `.corrupt` ⇒ boot rỗng ⇒ lần lưu sau
     ghi 1 tài khoản đè lên 3 tài khoản thật. Mất dữ liệu, không dấu vết.
  B. BYTES hỏng (`UnicodeDecodeError`) hoặc JSON không parse được ⇒ bản ghi
     thật sự không đọc được, phải cách ly giữ lại để người dùng cứu.

Nếu code xử lý sai (A) thì dữ liệu thật biến mất — đó là lý do file này tồn tại.

KHÔNG BAO GIỜ chạm `data/` thật: mọi test dựng thư mục %TEMP% rồi trỏ
`store.DATA_DIR`/`ACC_FILE`/`CFG_FILE`/`PROXY_FILE` trước khi dựng `Store`.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.store as store                      # noqa: E402

REAL_DATA = ROOT / "data"

THREE = [
    {"id": "a1", "contest": "bhtg", "phone": "0900000001", "password": "p1"},
    {"id": "a2", "contest": "qdnd", "email": "u2@x", "password": "p2"},
    {"id": "a3", "contest": "atgt", "phone": "0900000003", "password": "p3"},
]


def _print_data() -> dict[str, str]:
    if not REAL_DATA.exists():
        return {}
    return {p.name: sha256(p.read_bytes()).hexdigest()
            for p in sorted(REAL_DATA.iterdir()) if p.is_file()}


_BEFORE = _print_data()


def tearDownModule() -> None:
    assert _print_data() == _BEFORE, "test đã ghi vào data/ thật"


class TempData(unittest.TestCase):
    """Mọi test chạy trên %TEMP%; `data/` thật chỉ được ĐỌC để so hash."""

    def setUp(self):
        self.td = tempfile.TemporaryDirectory(prefix="ch_test_")
        self.addCleanup(self.td.cleanup)
        self.tmp = Path(self.td.name)
        self._old = (store.DATA_DIR, store.ACC_FILE, store.CFG_FILE,
                     store.PROXY_FILE)
        store.DATA_DIR = self.tmp
        store.ACC_FILE = self.tmp / "accounts.json"
        store.CFG_FILE = self.tmp / "config.json"
        store.PROXY_FILE = self.tmp / "proxies.json"
        self.addCleanup(self._restore)                # LUÔN trả lại, kể cả khi fail

    def _restore(self):
        (store.DATA_DIR, store.ACC_FILE, store.CFG_FILE,
         store.PROXY_FILE) = self._old

    def write_accounts(self, data=THREE) -> Path:
        p = self.tmp / "accounts.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        return p


class LockedGoodFileTests(TempData):
    """(A) File TỐT đang bị process khác giữ ⇒ không được đụng vào."""

    def _store_with_locked_read(self):
        """Đọc `accounts.json` luôn ném PermissionError; các file khác đọc thật."""
        real = Path.read_text

        def locked(self, *a, **kw):
            if self.name == "accounts.json":
                raise PermissionError(13, "being used by another process")
            return real(self, *a, **kw)

        with patch.object(Path, "read_text", locked):
            return store.Store()

    def test_read_error_does_not_rename_a_good_file(self):
        p = self.write_accounts()
        before = p.read_bytes()
        self._store_with_locked_read()
        self.assertTrue(p.exists(), "file TỐT bị đổi tên chỉ vì đang bị khoá")
        self.assertEqual(before, p.read_bytes(), "bytes gốc đã bị sửa")

    def test_read_error_creates_no_corrupt_copy(self):
        self.write_accounts()
        self._store_with_locked_read()
        self.assertEqual([], [x.name for x in self.tmp.iterdir()
                              if x.name.endswith(".corrupt")],
                         "đọc lỗi không phải file hỏng — không được cách ly")

    def test_three_accounts_survive_a_save_after_a_read_error(self):
        """Hậu quả nặng nhất: boot rỗng rồi lưu ⇒ ghi đè mất 3 tài khoản thật."""
        p = self.write_accounts()
        st = self._store_with_locked_read()
        self.assertEqual([], st.accounts, "không đọc được thì boot rỗng — chấp nhận")
        st.accounts = list(THREE)               # user thêm 1 cái nữa lúc đang bị khoá
        st.save_accounts()
        after = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(3, len(after), f"mất tài khoản thật: {after}")
        self.assertEqual(["a1", "a2", "a3"], sorted(a["id"] for a in after))


class CorruptBytesTests(TempData):
    """(B) Bytes thật sự hỏng ⇒ phải cách ly, giữ lại bản để cứu."""

    def test_invalid_utf8_is_quarantined(self):
        p = self.tmp / "accounts.json"
        bad = b'\xff\xfe\x00garbage[{"id":'
        p.write_bytes(bad)
        st = store.Store()                      # KHÔNG được ném ra ngoài
        self.assertEqual([], st.accounts)
        self.assertFalse(p.exists(), "file bytes hỏng phải được đổi tên")
        self.assertEqual(bad, (self.tmp / "accounts.json.corrupt").read_bytes(),
                         "bản hỏng phải giữ NGUYÊN BYTES để người dùng cứu")

    def test_truncated_json_is_quarantined(self):
        p = self.write_accounts()
        p.write_text('[{"id":"a1","contest":"bhtg"', encoding="utf-8")
        store.Store()
        self.assertFalse(p.exists())
        self.assertTrue((self.tmp / "accounts.json.corrupt").exists())

    def test_quarantine_does_not_eat_the_next_good_save(self):
        """Sau khi cách ly, app phải ghi được bình thường."""
        p = self.write_accounts()
        p.write_bytes(b'\xff\xfe')
        st = store.Store()
        st.accounts = [{"id": "new", "contest": "bhtg"}]
        st.save_accounts()
        self.assertEqual([{"id": "new", "contest": "bhtg"}],
                         json.loads(p.read_text(encoding="utf-8")))


class RealDataUntouchedTests(unittest.TestCase):
    def test_data_dir_bytes_unchanged(self):
        self.assertEqual(_BEFORE, _print_data(), "data/ thật đã bị sửa")

    def test_no_temp_dirs_left_in_repo(self):
        strays = [p.name for p in ROOT.glob("ch_test_*")]
        self.assertEqual([], strays, "test để lại thư mục tạm trong repo")


if __name__ == "__main__":
    unittest.main(verbosity=2)
