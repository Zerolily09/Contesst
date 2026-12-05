# -*- coding: utf-8 -*-
"""Static check: tên được GỌI mà không định nghĩa ở đâu (lớp lỗi NameError).

`ast.parse` chỉ kiểm tra CÚ PHÁP — không kiểm tra "tên này có tồn tại
không". Lỗi thật đã xảy ra trong app: `app_web.py` gọi `_save_submitted(...)`
nhưng hàm CHƯA ĐƯỢC ĐỊNH NGHĨA ⇒ mọi lần nộp bài thành công đều ném
NameError ⇒ user báo "nộp xong bị lỗi" dù server đã nhận bài.

Test này dùng stdlib `symtable`:
  - symbol `is_referenced()` + `is_global()` = tên được ĐỌC từ module scope
  - nếu tên không có trong bảng module và không phải builtin ⇒ NameError

Chạy:  python -m unittest tests.test_static
"""
from __future__ import annotations

import builtins
import symtable
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__",
                                 "__package__", "__builtins__", "__loader__",
                                 "__debug__"}


def _bound_names(table) -> set[str]:
    """Tên scope này BỊ GÁN (biến, tham số, import)."""
    return {s.get_name() for s in table.get_symbols()
            if s.is_assigned() or s.is_parameter() or s.is_imported()}


def undefined_names(path: Path) -> list[tuple[str, str]]:
    """Danh sách (scope, tên) được đọc mà không định nghĩa."""
    src = path.read_text(encoding="utf-8-sig")
    top = symtable.symtable(src, str(path), "exec")
    module_names = _bound_names(top)
    out: list[tuple[str, str]] = []

    def walk(tb, scope_path: str):
        for s in tb.get_symbols():
            name = s.get_name()
            if not s.is_referenced():
                continue
            if s.is_assigned() or s.is_parameter() or s.is_imported():
                continue          # local / param: tự định nghĩa
            if not s.is_global():
                continue          # free = biến scope cha (closure) ⇒ hợp lệ
            if name in module_names or name in BUILTINS:
                continue
            out.append((scope_path, name))
        for c in tb.get_children():
            walk(c, scope_path + "/" + c.get_name() + ":" + str(c.get_lineno()))

    for c in top.get_children():
        walk(c, c.get_name() + ":" + str(c.get_lineno()))
    for s in top.get_symbols():
        name = s.get_name()
        if s.is_referenced() and not s.is_assigned() and not s.is_imported():
            if name not in module_names and name not in BUILTINS:
                out.append(("<module>", name))
    return out


class UndefinedNameTests(unittest.TestCase):
    """MỌI tên được gọi trong app phải tồn tại."""

    def _targets(self) -> list[Path]:
        return [ROOT / "app_web.py"] + sorted((ROOT / "core").glob("*.py"))

    def test_no_undefined_global_names(self):
        bad = []
        for p in self._targets():
            for scope, name in undefined_names(p):
                bad.append("%s: %s (%s)" % (p.name, name, scope))
        self.assertEqual([], bad, "tên gọi mà không định nghĩa:\n" + "\n".join(bad))

    def test_checker_catches_a_removed_function(self):
        """Chứng minh checker thật sự bắt lỗi (mutation test).

        Xoá `def _save_submitted(...)` khỏi app_web.py ⇒ checker phải BÁO.
        Nếu checker im lặng thì nó vô dụng — giống hệt bug đã xảy ra.
        """
        src = (ROOT / "app_web.py").read_text(encoding="utf-8-sig")
        i = src.find("def _save_submitted(")
        self.assertNotEqual(-1, i, "app_web.py phải còn _save_submitted")
        j = src.find("\ndef ", i + 10)
        self.assertNotEqual(-1, j)
        mutated = src[:i] + src[j + 1:]
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())) / "mut.py"
        tmp.write_text(mutated, encoding="utf-8")
        names = {n for _, n in undefined_names(tmp)}
        self.assertIn("_save_submitted", names,
                      "checker phải bắt được hàm bị xoá (mutation test)")


if __name__ == "__main__":
    unittest.main(verbosity=2)
