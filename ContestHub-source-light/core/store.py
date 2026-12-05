"""
ContestHub — core: phiên HTTP có proxy, quản lý tài khoản, gọi AI.
Không phụ thuộc GUI; app_web.py chỉ bọc lại thành pywebview api.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import http.cookiejar as cookiejar

BASE_DIR = Path(__file__).resolve().parent.parent
# đóng gói .exe: DATA phải cạnh file .exe (portable), không nằm trong _MEIPASS
import sys as _sys
if getattr(_sys, "frozen", False):
    BASE_DIR = Path(_sys.executable).resolve().parent
DATA_DIR = BASE_DIR / "data"
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    # data/ trên ổ read-only: trước đây PermissionError ngay lúc IMPORT ⇒ bản
    # .exe không console chết trắng màn hình, không log. Cứ chạy tiếp; lỗi ghi
    # sẽ hiện ra ở save_cfg (dict {ok:False, error}) thay vì giết app.
    pass
ACC_FILE = DATA_DIR / "accounts.json"
CFG_FILE = DATA_DIR / "config.json"
_ORIG = {"ACC_FILE": ACC_FILE, "CFG_FILE": CFG_FILE}


def _dp(name: str, fname: str) -> Path:
    """Đường dẫn file trong data/, tính tại LÚC DÙNG theo DATA_DIR hiện hành.

    Trước đây 3 Path đóng băng ngay lúc import ⇒ đổi DATA_DIR (test chạy trên
    bản sao) không di chuyển gì: `ProxyPool().save()` vẫn ghi vào data/ THẬT
    của user — đúng cách data/proxies.json xuất hiện giữa một session test.

    Gán đè trực tiếp (test cũ đặt ACC_FILE/CFG_FILE/PROXY_FILE) vẫn thắng:
    coi là gán đè khi giá trị khác bản gốc lúc import.
    """
    cur = globals().get(name)
    if isinstance(cur, Path) and _ORIG.get(name, cur) != cur:
        return cur
    return DATA_DIR / fname

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")

_lock = threading.RLock()

# ponytail: trần 16 MB cho MỌI thân phản hồi. Trang thi / JSON API thật chỉ vài
# trăm KB; không có trần thì một URL trỏ vào file/media vài GB làm app ăn hết
# RAM rồi bị OS kill. Cần tải file lớn thì mở đường riêng, đừng nâng số này.
_MAX_BODY = 16 * 1024 * 1024


# ---------------------------------------------------------------- cấu hình
DEFAULT_CFG: dict[str, Any] = {
    "theme": "dark",
    "accent": "#4C8DFF",
    "provider": {
        "base_url": "http://127.0.0.1:20128/v1",
        "api_key": "",
        "model": "gpt-4o-mini",
        "temperature": 0.7,
        "max_tokens": 2200,
        "timeout": 90,
    },
    "ui": {"density": "compact", "font_size": 13},
}


def _restore_from_bak(path: Path) -> list | None:
    """Khôi phục danh sách từ .bak. Trả None nếu .bak không dùng được."""
    try:
        bak = path.with_suffix(path.suffix + ".bak")
        if not bak.exists():
            return None
        d = json.loads(bak.read_text(encoding="utf-8"))
        if not isinstance(d, list):
            return None
        return [a for a in d if isinstance(a, dict)]
    except Exception:
        return None


def _read_json(path: Path, fallback: Any) -> Any:
    if not path.exists():
        return fallback
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        # BYTE hỏng — file thật sự không đọc được, phải đi xuống quarantine.
        text = None
    except Exception:
        # ĐỌC lỗi ≠ file HỎNG. File đang bị process khác giữ (ContestHub chạy 2
        # bản cùng trỏ 1 data/) hoặc quyền tạm thời ⇒ PermissionError. Đổi tên
        # ở đây là biến accounts.json TỐT thành .corrupt, boot với danh sách
        # rỗng, rồi lần lưu kế tiếp xoá sạch tài khoản (đã tái hiện được).
        return fallback
    if text is not None:
        try:
            return json.loads(text)
        except Exception:
            pass                      # JSON hỏng ⇒ quarantine bên dưới
    # File HỎNG (sửa tay sai, đĩa lỗi, ghi dở): ĐỔI TÊN giữ lại bản hỏng
    # rồi trả fallback. Không đổi tên thì lần ghi kế tiếp sẽ ghi đè mất
    # sạch tài khoản/mật khẩu mà không ai biết.
    _quarantine(path)
    return fallback


def _read_state(path: Path, lenient: bool = False) -> tuple[str, Any]:
    """Đọc file JSON mà KHÔNG đụng vào nó. Trả (trạng thái, dữ liệu):

      "missing" — file không tồn tại
      "ok"      — parse được (dữ liệu có thể sai kiểu, kiểm tra sau)
      "corrupt" — bytes đọc được nhưng JSON hỏng ⇒ phải cách ly
      "locked"  — ĐỌC lỗi (process khác giữ file / quyền) ⇒ KHÔNG cách ly

    `lenient=True` ⇒ khi read_text lỗi, thử đọc BYTES thô: file có thể vẫn
    TỐT (read_text lỗi vì quyền/kiểu mã hoá) ⇒ coi như "ok". Dùng khi GHI:
    merge với dữ liệu trên đĩa. Boot thì KHÔNG lenient — boot với dữ liệu
    không đọc được làm user tưởng mất sạch tài khoản.
    """
    try:
        if not path.exists():
            return "missing", None
    except OSError:
        return "locked", None
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "corrupt", None
    except Exception:
        # ĐỌC lỗi (process khác giữ file / quyền) ⇒ KHÔNG phải file hỏng.
        # lenient: thử đọc BYTES thô — file có thể vẫn TỐT (read_text lỗi vì
        # quyền/kiểu mã hoá) ⇒ coi như "ok". Không đọc được ⇒ "locked" ⇒ không
        # cách ly, không ghi đè.
        if lenient:
            try:
                return "ok", json.loads(path.read_bytes().decode("utf-8"))
            except Exception:
                pass
        return "locked", None
    try:
        return "ok", json.loads(text)
    except Exception:
        return "corrupt", None


def _quarantine(path: Path) -> None:
    """Đổi tên file hỏng thành .corrupt (giữ nguyên bytes cho user cứu).

    Bản .corrupt CŨ phải được XOAY VÒNG (.corrupt.1, .corrupt.2, …), không
    được đè: lần hỏng thứ 2 sẽ xoá mất bản hỏng thứ 1 — mà đó có thể là
    bản user cứu được.
    """
    try:
        target = path.with_suffix(path.suffix + ".corrupt")
        n = 1
        while target.exists() and n < 10:
            target = path.with_suffix(path.suffix + f".corrupt.{n}")
            n += 1
        path.replace(target)
    except Exception:
        try:
            target = path.with_suffix(path.suffix + ".corrupt")
            n = 1
            while target.exists() and n < 10:
                target = path.with_suffix(path.suffix + f".corrupt.{n}")
                n += 1
            shutil.copy2(path, target)
        except Exception:
            pass


def _json_ok(path: Path, expect: type | None = None) -> bool:
    """File tồn tại, parse JSON được, và (nếu có) đúng kiểu container mong muốn.

    Dùng để KIỂM TRA file trước khi đè lên bản .bak — file hỏng không được
    đè lên bản sao tốt.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return expect is None or isinstance(data, expect)


def _backup(path: Path, expect: type | None = None) -> None:
    """Copy file hiện tại thành .bak trước khi ghi đè (accounts.json chứa
    mật khẩu — file hay bị sửa tay nhất, hỏng là mất sạch tài khoản).

    PHẢI COPY, không được `replace()` (move): move xong mà `_write_json` lỗi
    (đầy đĩa/quyền) thì file gốc BIẾN MẤT, chỉ còn .bak → app khởi động với
    danh sách rỗng và user mất sạch tài khoản.

    File hiện tại HỎNG (JSON không parse được / sai kiểu) thì KHÔNG copy:
    .bak tốt là bản cứu DUY NHẤT, không được đè bằng bytes hỏng.
    """
    try:
        if path.exists() and _json_ok(path, expect):
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
    except Exception:
        pass


def _seed_bak(path: Path) -> None:
    """Lần ghi ĐẦU TIÊN (file chưa tồn tại) ⇒ tạo .bak từ file vừa ghi.

    Để luôn có 1 bản cứu: không có .bak thì lần ghi sau hỏng là mất sạch.
    """
    try:
        bak = path.with_suffix(path.suffix + ".bak")
        if path.exists() and not bak.exists():
            shutil.copy2(path, bak)
    except Exception:
        pass


def _merge_by_id(disk: list, mine: list) -> list:
    """Gộp 2 danh sách dict theo `id` — bản trong RAM (mới hơn) thắng.

    2 bản ContestHub cùng trỏ 1 data/: process B có snapshot CŨ, ghi đè cả
    list sẽ XOÁ bản ghi process A vừa thêm (lost update). Ở đây giữ lại mọi
    id chỉ có ở đĩa.

    Thứ tự: list của RAM trước (index của `self.accounts` giữ nguyên), phần
    chỉ có ở đĩa thêm vào cuối.
    """
    def key(a: dict) -> Any:
        aid = a.get("id")
        if aid:
            return ("id", str(aid))
        # Bản ghi cũ không có id ⇒ khoá theo (contest, phone/email), đừng gộp
        # nhầm 2 bản ghi khác nhau.
        ident = str(a.get("phone") or a.get("email") or "")
        if ident or a.get("contest"):
            return ("k", str(a.get("contest") or ""), ident)
        try:
            return ("raw", json.dumps(a, sort_keys=True, ensure_ascii=False, default=str))
        except Exception:
            return ("raw", repr(sorted(a.items(), key=lambda kv: str(kv[0]))))
    out: dict[Any, dict] = {}
    for a in mine:
        if isinstance(a, dict):
            out[key(a)] = a
    for a in disk:
        if isinstance(a, dict) and key(a) not in out:
            out[key(a)] = a
    return list(out.values())


def _restrict(path: Path) -> None:
    """Khoá quyền đọc file trong data/ — chỉ user hiện tại + SYSTEM/Administrators.

    Trước đây chỉ accounts/config/proxies được khoá; answers.json và
    contests.json nằm trong data/ kế thừa quyền ⇒ ai đăng nhập máy này
    cũng đọc được. Windows: icacls /inheritance:r + grant từng user.
    """
    try:
        os.chmod(path, 0o600)                          # POSIX / WSL
    except Exception:
        pass
    if os.name == "nt":
        try:
            import subprocess
            user = os.environ.get("USERNAME") or ""
            if user:
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r",
                     "/grant:r", f"{user}:(F)", "/grant:r", "SYSTEM:(F)",
                     "/grant:r", "Administrators:(F)"],
                    timeout=15, check=False,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:
            pass


def _replace_with_retry(tmp: Path, path: Path, tries: int = 8) -> None:
    """`tmp.replace(path)` nhưng thử lại khi Windows báo sharing violation.

    2 bản ContestHub cùng trỏ 1 data/ ⇒ `os.replace` lên file vừa bị process kia
    mở trả `PermissionError [WinError 5] Access is denied` (đo được 15/120 lần
    ghi thật). Chỉ cần chờ file được đóng là xong — không cần logic phức tạp.
    """
    last: Exception | None = None
    for i in range(max(1, tries)):
        try:
            tmp.replace(path)
            return
        except PermissionError as e:
            last = e
            time.sleep(0.02 * (i + 1))
    raise last if last else OSError("replace failed")


def _write_json(path: Path, data: Any) -> None:
    # Tên .tmp phải KHÁC nhau giữa các process: `accounts.json.tmp` dùng
    # chung ⇒ process B `replace()` trước, process A gặp FileNotFoundError
    # ⇒ mất lần lưu. Thêm PID (và thread id cho chắc) cho tên tạm riêng.
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    text = json.dumps(data, ensure_ascii=False, indent=2)
    try:
        # fsync trước replace: nếu chỉ replace rồi mất điện, metadata có thể
        # ghi trước khi dữ liệu xuống đĩa -> file dài 0 byte. accounts.json
        # chứa mật khẩu, mất là mất sạch.
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        # Hạn chế quyền đọc: docstring Store đã hứa "file 0600" nhưng trước đây
        # KHÔNG có chmod nào — ai đăng nhập máy này cũng đọc được mật khẩu.
        # Khoá MỌI file trong data/ (trước đây chỉ accounts/config/proxies).
        # Luôn khoá: trước đây có guard `path.parent == DATA_DIR`, nhưng DATA_DIR
        # là Path đóng băng lúc import — test/probe đổi DATA_DIR rồi ghi thì guard
        # trật ⇒ accounts.json (mật khẩu) rơi vào thư mục kế thừa ACL. icacls trên
        # file không cần khoá là vô hại, chỉ tốn ~30ms.
        _restrict(tmp)
        _replace_with_retry(tmp, path)
    except Exception:
        try:
            tmp.unlink()             # không để lại .tmp rác (chứa mật khẩu)
        except OSError:
            pass
        raise


def _lock_existing() -> None:
    """Khoá lần đầu các file data/ ĐÃ CÓ sẵn (file cũ chưa qua _write_json).

    Ví dụ answers.json + contests.json tạo từ bản cũ ⇒ vẫn kế thừa quyền.
    """
    try:
        for f in DATA_DIR.iterdir():
            if f.is_file():
                _restrict(f)
    except Exception:
        pass


class Store:
    """Bền vững: cấu hình + danh sách tài khoản (mật khẩu lưu cục bộ, file 0600)."""

    def __init__(self) -> None:
        self.cfg: dict[str, Any] = self._merge(DEFAULT_CFG, _read_json(_dp("CFG_FILE", "config.json"), {}))
        acc_path = _dp("ACC_FILE", "accounts.json")
        state, raw = _read_state(acc_path)
        if state == "corrupt":
            # File hỏng ⇒ cách ly (giữ bytes cho user) rồi THỬ cứu bằng .bak.
            # Trước đây boot với danh sách RỖNG trong khi .bak còn đủ 3 tài
            # khoản ⇒ user tưởng mất sạch, app lại lưu [] đè lên .bak.
            _quarantine(acc_path)
            raw = _restore_from_bak(acc_path) or []
        elif state == "locked":
            raw = []                      # file đang bị giữ — KHÔNG đụng vào
        elif state == "missing":
            raw = []
        if not isinstance(raw, list):
            raw = []
        # Phan tu rac ("test", 123) lam `dict(a)` no ValueError o Api.accounts()
        # => boot reject => grid treo "dang tai..." vinh vien, khong thong bao.
        self.accounts = [a for a in raw if isinstance(a, dict)]
        # id đã bị XOÁ trong process này — không được hồi sinh khi merge với đĩa.
        self._deleted_ids: set[str] = set()
        _lock_existing()

    @staticmethod
    def _merge(base: dict, over: dict) -> dict:
        out = dict(base)
        # config.json co the la JSON HOP LE nhung khong phai object (vd `[]`, `5`,
        # `"x"`) — nguoi dung sua tay hay gay ra. `.items()` se no AttributeError
        # ngay luc import => app khong mo, chay khong console thi im lang tuyet doi.
        if not isinstance(over, dict):
            return dict(base)
        for k, v in over.items():
            if isinstance(out.get(k), dict) and not isinstance(v, dict):
                # config.json sửa tay: "provider": [] — giữ mặc định. Nhận giá
                # trị sai kiểu thì cfg["provider"] thành list và mọi chỗ
                # `cfg["provider"].get(...)` nổ ⇒ không lưu được cấu hình nữa.
                continue
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = Store._merge(out[k], v)
            else:
                out[k] = v
        return out

    def save_cfg(self, patch: dict[str, Any]) -> dict[str, Any]:
        with _lock:
            self.cfg = self._merge(self.cfg, patch if isinstance(patch, dict) else {})
            p = _dp("CFG_FILE", "config.json")
            _backup(p, dict)          # .bak chỉ khi file hiện tại parse được
            _write_json(p, self.cfg)
            _seed_bak(p)              # lần ghi đầu ⇒ có .bak để cứu
            return self.cfg

    def save_accounts(self) -> None:
        with _lock:
            p = _dp("ACC_FILE", "accounts.json")
            # RE-READ trước khi ghi: 2 bản ContestHub cùng trỏ 1 data/ thì
            # bản này có snapshot CŨ; ghi đè cả list sẽ XOÁ tài khoản bản
            # kia vừa thêm (lost update). Gộp theo `id`, RAM thắng.
            state, disk = _read_state(p, lenient=True)
            if state == "locked":
                # File KHÔNG đọc được (đang bị giữ) — merge cũng không đáng
                # tin. Ghi đè lúc này = XOÁ sạch tài khoản của tiến trình kia.
                # Ném lỗi để caller báo user.
                raise OSError("accounts.json đang bị ứng dụng khác giữ — "
                              "đã dừng lưu để không mất tài khoản")
            if not isinstance(disk, list):
                disk = []
            merged = _merge_by_id([a for a in disk if isinstance(a, dict)], self.accounts)
            # id đã xoá trong process này: đĩa có lại ⇒ vẫn xoá (delete là ý
            # user, không được merge hồi sinh bản ghi đã bị xoá). Nếu user
            # thêm lại đúng id đó thì coi như còn sống.
            live = {str(a.get("id")) for a in self.accounts if a.get("id")}
            gone = self._deleted_ids - live
            if gone:
                merged = [a for a in merged
                          if not (a.get("id") and str(a["id"]) in gone)]
            self.accounts = merged
            _backup(p, list)
            _write_json(p, self.accounts)
            _seed_bak(p)              # lần ghi đầu ⇒ có .bak để cứu

    def fill_account_fields(self, contest: str, apply_fn) -> int:
        """Áp `apply_fn(acc) -> dict|None` lên mọi tài khoản của 1 cuộc thi, TRONG lock.

        ROOT CAUSE của race cũ: `refresh_contests` sửa trực tiếp `a[f] = v` trên
        object trong `self.accounts` (list dùng chung) mà KHÔNG lock, rồi
        `save_accounts()` ghi cả list. Thread khác `append` cùng lúc →
        RuntimeError / mất bản ghi. Đi qua đây thì read-modify-write là atomic.

        Trả số tài khoản đã đổi (0 = không ghi gì).
        """
        n = 0
        with _lock:
            for a in self.accounts:
                if a.get("contest") != contest:
                    continue
                patch = apply_fn(a)
                if patch:
                    a.update(patch)
                    n += 1
            if n:
                self.save_accounts()
        return n

    def upsert_account(self, acc: dict[str, Any]) -> dict[str, Any]:
        with _lock:
            # ưu tiên khớp theo `id`: nếu khớp theo (contest, phone/email) mà
            # user đã ĐỔI SĐT/email thì sẽ tạo bản ghi trùng id, và
            # _account(id) vẫn trả bản ghi CŨ → đăng nhập dùng dữ liệu cũ
            if acc.get("id"):
                for i, a in enumerate(self.accounts):
                    if a.get("id") == acc["id"]:
                        acc["id"] = a.get("id")
                        self.accounts[i] = {**a, **acc}
                        self.save_accounts()
                        return self.accounts[i]
            key = (acc.get("contest"), acc.get("phone") or acc.get("email"))
            for i, a in enumerate(self.accounts):
                if (a.get("contest"), a.get("phone") or a.get("email")) == key:
                    acc["id"] = a.get("id") or self._new_id()
                    self.accounts[i] = {**a, **acc}
                    self.save_accounts()
                    return self.accounts[i]
            acc["id"] = acc.get("id") or self._new_id()
            self.accounts.append(acc)
            self.save_accounts()
            return acc

    def delete_account(self, acc_id: str) -> bool:
        with _lock:
            n = len(self.accounts)
            self.accounts = [a for a in self.accounts if a.get("id") != acc_id]
            if len(self.accounts) != n:
                # Ghi nhớ id đã xoá: merge với đĩa KHÔNG được hồi sinh nó.
                self._deleted_ids.add(str(acc_id))
                self.save_accounts()
                return True
            return False

    @staticmethod
    def _new_id() -> str:
        """ID DUY NHẤT. Trước đây dùng ms cắt 9 số + len(str(time)) nên 2 lần
        gọi trong cùng 1 ms (dán danh sách tài khoản hàng loạt) ra CÙNG id →
        delete_account(id) xoá mất cả 2 tài khoản."""
        import uuid
        return "acc_" + uuid.uuid4().hex[:12]


# ---------------------------------------------------------------- HTTP
def install_pysocks() -> str:
    """Tự cài PySocks (chỉ cần khi user dán proxy socks5://). Trả '' nếu OK."""
    import subprocess
    import sys
    # Dưới .exe, sys.executable là ContestHub.exe → "-m pip" sẽ MỞ LẠI CHÍNH APP
    # (im lặng, không cài gì). Phải tìm python thật.
    if getattr(sys, "frozen", False):
        import shutil
        py = shutil.which("python") or shutil.which("py")
        if not py:
            return ("máy chưa có Python nên không cài được PySocks — "
                    "proxy socks5 sẽ không dùng được (http proxy vẫn OK)")
        exe = [py, "-m", "pip"]
    else:
        exe = [sys.executable, "-m", "pip"]
    try:
        subprocess.run(exe + ["install", "--quiet", "PySocks"],
                       timeout=180, check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        return f"không cài được PySocks: {e}"
    return ""


class Session:
    """1 phiên HTTP = 1 cookie jar + proxy riêng (proxy tính theo TỪNG tài khoản)."""

    def __init__(self, proxy: str = "") -> None:
        self.jar = cookiejar.MozillaCookieJar()
        # accounts.json sửa tay: "proxy": 123 ⇒ .strip() nổ AttributeError
        self.proxy = str(proxy or "").strip()
        self.socks = False
        # Hạn TUYỆT ĐỐI (time.monotonic) cho cả chuỗi request của 1 thao tác
        # người dùng. 0 = không hạn (thread nền). Mỗi adapter tự đặt timeout
        # 30/25s cho TỪNG request, nhưng BHTG.status() nối 4 request ⇒ 90s;
        # không có hạn tổng thì trang thi nhận TCP mà không trả lời làm UI treo.
        # Hạn thuộc TỪNG THREAD (threading.local), KHÔNG phải thuộc Session:
        # Session được cache theo tài khoản nên 2 thao tác song song (bấm
        # "Làm mới" rồi bấm "Đăng nhập") dùng CHUNG 1 Session. Trước đây hạn là
        # thuộc tính chung ⇒ thread sau đọc "mốc cũ" đã lỗi thời rồi ghi lại
        # ⇒ session bị đầu độc vĩnh viễn: mọi request sau đó trả ngay
        # "ERR hết thời gian chờ trang thi" mà không chạm mạng, không tự hồi phục.
        self._dl = threading.local()
        self.proxy_used = ""      # url đã dùng thật — để UI hiện
        handlers: list[Any] = [urllib.request.HTTPCookieProcessor(self.jar)]
        self.proxy_err = ""
        if self.proxy:
            from urllib.parse import unquote, urlparse
            pu = urlparse(self.proxy)
            scheme = (pu.scheme or "").lower()
            try:
                # `pu.port` NÉM ValueError khi port > 65535 / không phải số
                # ("http://h:99999", "socks5://h:abc"). Trước đây lỗi này
                # thoát ra ngoài __init__ ⇒ Api.save_account / check_proxy nổ
                # ngay khi user dán proxy sai, không có thông báo.
                port = pu.port
            except ValueError as e:
                self.proxy_err = f"proxy sai cổng: {e}"
                self.proxy = ""
                port = None
                scheme = ""
            host = pu.hostname or ""
            if self.proxy and not host:
                self.proxy_err = "proxy thiếu host"
                self.proxy = ""
            if self.proxy and scheme.startswith(("socks5", "socks4")):
                # urllib không hiểu SOCKS -> cần PySocks + SocksiPyHandler
                try:
                    import socks  # noqa: F401  (PySocks)
                except ImportError:
                    self.proxy_err = install_pysocks()
                try:
                    import socks  # noqa: F401
                    from sockshandler import SocksiPyHandler
                    rdns = scheme in ("socks5h", "socks4a")
                    handlers.append(SocksiPyHandler(
                        socks.SOCKS5 if "5" in scheme else socks.SOCKS4,
                        host, port or 1080, rdns,
                        username=unquote(pu.username) if pu.username else None,
                        password=unquote(pu.password) if pu.password else None))
                    self.proxy_used = self.proxy
                    self.proxy = ""      # đã xử lý qua handler
                    self.socks = True
                except Exception as e:
                    self.proxy_err = f"không dùng được SOCKS: {e}"
                    self.proxy = ""
            elif self.proxy and scheme in ("http", "https"):
                # HTTP proxy: ProxyHandler nhận host:port KHÔNG kèm credentials.
                # Mật khẩu phải tự gắn vào header, kể cả tunnel CONNECT.
                # IPv6 phải bọc []: "::1:8080" bị hiểu là host "::1:8080" hỏng.
                hn = f"[{host}]" if ":" in host else host
                netloc = f"{hn}:{port or 8080}"
                handlers.append(urllib.request.ProxyHandler({"http": netloc, "https": netloc}))
                if pu.username:
                    handlers.append(_TunnelProxyAuth(unquote(pu.username),
                                                     unquote(pu.password or "")))
                self.proxy_used = self.proxy
                self.proxy = ""
            elif self.proxy:
                self.proxy_err = f"không hỗ trợ scheme '{scheme}'"
                self.proxy = ""
            if self.proxy:
                handlers.append(urllib.request.ProxyHandler({"http": self.proxy, "https": self.proxy}))
                self.proxy_used = self.proxy
        # Xác minh chứng thư BẬT. Đã test từng host (2026-12-03):
        # antoangiaothong.dantri.com.vn, cuocthi.div.gov.vn, tracnghiem.qdnd.vn,
        # bing, duckduckgo, ipify — tất cả verify OK với CA hệ thống.
        handlers.append(urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self.op = urllib.request.build_opener(*handlers)
        self.op.addheaders = [("User-Agent", UA), ("Accept-Language", "vi-VN,vi;q=0.9"),
                              ("Accept", "text/html,application/xhtml+xml,*/*;q=0.8")]

    @property
    def deadline(self) -> float:
        """Hạn của THREAD đang chạy (0 = không hạn)."""
        return getattr(self._dl, "v", 0.0)

    @deadline.setter
    def deadline(self, v: float) -> None:
        self._dl.v = v

    def request(self, method: str, url: str, body: bytes | None = None,
                ctype: str | None = None, referer: str | None = None,
                timeout: int = 30, headers: dict | None = None) -> tuple[int, str, str]:
        if self.proxy_err:
            return 0, url, "ERR cấu hình proxy: " + self.proxy_err
        if self.deadline:
            # cắt timeout từng request theo ngân sách còn lại của thao tác
            import time as _t
            left = self.deadline - _t.monotonic()
            if left <= 0.05:
                return 0, url, "ERR hết thời gian chờ trang thi (quá tải) — thử lại sau"
            timeout = min(timeout, left)
        try:
            # giá trị do người dùng dán (proxy/kỳ thi) có thể thành URL rác ⇒
            # Request() ném ValueError NGAY, ngoài mọi except ⇒ nút bấm chết.
            r = urllib.request.Request(url, data=body, method=method)
        except Exception as e:
            return 0, url, f"ERR URL không hợp lệ: {e}"
        if ctype:
            r.add_header("Content-Type", ctype)
        if referer:
            r.add_header("Referer", referer)
        # header tuỳ biến: QĐND từ 30/11/2026 bắt buộc `X-Exam-Token` trên MỌI
        # POST /ajax/apiservices.asmx/*, thiếu thì server trả 500
        # "Reload the exam page and try again."
        for hk, hv in (headers or {}).items():
            if hv:
                r.add_header(hk, str(hv))
        try:
            with self.op.open(r, timeout=timeout) as f:
                raw = f.read(_MAX_BODY)
                return f.status, f.geturl(), raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, url, e.read(_MAX_BODY).decode("utf-8", "replace")
        except Exception as e:  # timeout, DNS, proxy chết
            return 0, url, f"ERR {type(e).__name__}: {e}"

    def get(self, url: str, referer: str | None = None, timeout: int = 30):
        return self.request("GET", url, referer=referer, timeout=timeout)

    def post_json(self, url: str, obj: Any, referer: str | None = None, timeout: int = 30):
        return self.request("POST", url, json.dumps(obj, ensure_ascii=False).encode(),
                            "application/json; charset=utf-8", referer, timeout)

    def post_form(self, url: str, fields: dict[str, str], referer: str | None = None, timeout: int = 30):
        from urllib.parse import urlencode
        return self.request("POST", url, urlencode(fields).encode(),
                            "application/x-www-form-urlencoded", referer, timeout)

    def post_raw(self, url: str, raw: str, ctype: str = "application/json; charset=utf-8",
                 referer: str | None = None, timeout: int = 30, headers: dict | None = None):
        return self.request("POST", url, raw.encode("utf-8"), ctype, referer, timeout,
                            headers=headers)


def check_proxy(proxy: str, timeout: int = 15) -> dict[str, Any]:
    """Đo proxy có sống không + IP thoát ra là gì."""
    if not proxy.strip():
        return {"ok": False, "error": "proxy rỗng"}
    s = Session(proxy)
    if s.proxy_err and not s.proxy:
        return {"ok": False, "error": s.proxy_err, "proxy": proxy}
    code, _, body = s.get("https://api.ipify.org?format=json", timeout=timeout)
    if code == 200:
        try:
            return {"ok": True, "ip": json.loads(body).get("ip", ""), "proxy": proxy}
        except Exception:
            return {"ok": True, "ip": body.strip()[:40], "proxy": proxy}
    return {"ok": False, "error": f"HTTP {code}: {body[:120]}", "proxy": proxy}


# ---------------------------------------------------------------- AI
def ai_complete(prompt: str, system: str, cfg: dict[str, Any]) -> str:
    """Gọi provider OpenAI-compatible. Trả về text hoặc chuỗi 'ERR ...'."""
    p = cfg.get("provider")
    # config.json sua tay: "provider": [] -> .get no AttributeError NGOAI try,
    # va "max_tokens": "2k" -> ValueError. Ca hai lam nut AI ket vinh vien.
    # KHONG duoc dung `or {}`: []/0/None deu falsy nen guard nay khong bao gio
    # chay, user nhan "chua cau hinh base_url" thay vi "sua config.json".
    if not isinstance(p, dict):
        return "ERR config: mục 'provider' trong config.json phải là object {...}"
    base = str(p.get("base_url") or "").rstrip("/")
    key = str(p.get("api_key") or "")
    model = str(p.get("model") or "gpt-4o-mini")
    if not base:
        return "ERR chưa cấu hình base_url của provider"
    # config.json sửa tay: "abc" (thiếu scheme) ⇒ Request() ném ValueError NGOÀI
    # mọi except ⇒ thoát ra tới JS thành promise reject câm, nút AI chết.
    if not base.lower().startswith(("http://", "https://")):
        return f"ERR base_url phải bắt đầu bằng http:// hoặc https:// (đang là '{base[:60]}')"
    url = base + "/chat/completions"
    try:
        temperature = float(p.get("temperature", 0.7))
    except (TypeError, ValueError):
        temperature = 0.7
    try:
        max_tokens = int(p.get("max_tokens", 2200))
    except (TypeError, ValueError):
        max_tokens = 2200
    try:
        timeout = int(p.get("timeout", 90))
    except (TypeError, ValueError):
        timeout = 90
    # config.json sửa tay: "timeout": 0 / -5 ⇒ urlopen ném
    # "Timeout value out of range" (ValueError) hoặc treo non-blocking
    # (WinError 10035). Trần dưới 1s cho lỗi là "số giây chờ" hợp lệ.
    timeout = max(1, timeout)
    payload = {
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": ([{"role": "system", "content": system}] if system else [])
                    + [{"role": "user", "content": prompt}],
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                                     method="POST")
    except ValueError as e:
        # base_url sửa tay còn ngoặc vuông ⇒ Request() ném "Invalid IPv6 URL"
        # NGOÀI try ⇒ promise reject câm, nút AI chết.
        return f"ERR base_url không hợp lệ: {e}"
    req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("Authorization", "Bearer " + key)
    # Xác minh chứng thư BẬT (đã test các host, 2026-12-03).
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as f:
            raw = f.read(_MAX_BODY).decode("utf-8", "replace")
        return _extract_content(raw)
    except urllib.error.HTTPError as e:
        return f"ERR HTTP {e.code}: {e.read(4096).decode('utf-8', 'replace')[:300]}"
    except Exception as e:
        return f"ERR {type(e).__name__}: {e}"


def _extract_content(raw: str) -> str:
    """Gateway có thể trả 1 object, nhiều object nối nhau, hoặc NDJSON.
    Lấy choice đầu tiên có content KHÔNG rỗng (bỏ qua chunk rỗng đầu dòng)."""
    text = (raw or "").strip()
    if not text:
        return "ERR phản hồi rỗng"

    def grab(obj):
        if not isinstance(obj, dict):
            return ""
        ch = obj.get("choices") or []
        if not isinstance(ch, list):
            return ""
        for c in ch:
            if not isinstance(c, dict):
                continue
            msg = c.get("message") or {}
            raw_c = msg.get("content") if isinstance(msg, dict) else None
            v = raw_c.strip() if isinstance(raw_c, str) else ""
            if not v:
                delta = c.get("delta") or {}
                raw_c = delta.get("content") if isinstance(delta, dict) else None
                v = raw_c.strip() if isinstance(raw_c, str) else ""
            if v:
                return v
        return ""

    try:
        d = json.loads(text)
        got = grab(d)
        if got:
            return got
    except Exception:
        pass

    # nhiều object nối nhau / NDJSON: dùng raw_decode quét lần lượt
    dec = json.JSONDecoder()
    i, found = 0, ""
    while i < len(text):
        while i < len(text) and text[i] not in "{[":
            i += 1
        if i >= len(text):
            break
        try:
            obj, end = dec.raw_decode(text, i)
        except Exception:
            i += 1
            continue
        got = grab(obj)
        if got:
            found = got
        i = end
    if found:
        return found
    return f"ERR không đọc được nội dung: {text[:200]}"


def ai_models(cfg: dict[str, Any]) -> dict[str, Any]:
    p = cfg.get("provider")            # xem ai_complete: `or {}` nuốt []/0/None
    if not isinstance(p, dict):
        return {"ok": False, "error": "mục 'provider' trong config.json phải là object {...}"}
    base = str(p.get("base_url") or "").rstrip("/")
    if not base:
        return {"ok": False, "error": "chưa có base_url"}
    if not base.lower().startswith(("http://", "https://")):
        # xem ai_complete: Request() ném ValueError ngoài try ⇒ promise reject câm
        return {"ok": False, "error": "base_url phải bắt đầu bằng http:// hoặc https://"}
    try:
        req = urllib.request.Request(base + "/models")
    except ValueError as e:
        # base_url sửa tay còn ngoặc vuông ⇒ "Invalid IPv6 URL" NGOÀI try.
        return {"ok": False, "error": f"base_url không hợp lệ: {e}"}
    if p.get("api_key"):
        req.add_header("Authorization", "Bearer " + str(p["api_key"]))
    # Xác minh chứng thư BẬT (đã test các host, 2026-12-03).
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=25, context=ctx) as f:
            d = json.loads(f.read(_MAX_BODY).decode("utf-8", "replace"))
        # /models trả {"data":[...]}. Gateway lạ có thể trả list trần, hoặc
        # "data": null, hoặc data là dict ⇒ .get() nổ hoặc ids rỗng im lặng.
        rows = d.get("data") if isinstance(d, dict) else d
        if not isinstance(rows, list):
            return {"ok": False, "error": "phản hồi /models không đúng định dạng"}
        ids = sorted({str(m.get("id")) for m in rows
                      if isinstance(m, dict) and m.get("id")})
        return {"ok": True, "models": ids, "count": len(ids)}
    except urllib.error.HTTPError as e:
        # Provider trả lỗi kèm body ({"error": {"message": ...}}) — body đó là
        # thông tin DUY NHẤT nói vì sao fail. Nuốt body chỉ còn
        # "HTTPError: HTTP Error 500" ⇒ user không biết cấu hình sai chỗ nào.
        try:
            body = e.read(4096).decode("utf-8", "replace")[:300]
        except Exception:
            body = ""
        return {"ok": False, "error": f"HTTP {e.code}: {body or e}"}
    except Exception as e:
        # Lỗi thô ("URLError: urlopen error [WinError 10061] …") không giúp
        # user biết phải làm gì. Câu tiếng Việt như `_user_msg` bên app_web.py.
        # KHÔNG import app_web (vòng phụ thuộc) — viết thẳng ở đây.
        low = str(e).lower()
        if isinstance(e, urllib.error.URLError) or "connection refused" in low:
            msg = "Không kết nối được máy chủ AI — kiểm tra mạng hoặc base_url."
        elif isinstance(e, TimeoutError) or "timed out" in low:
            msg = "Máy chủ AI phản hồi quá chậm — thử lại sau."
        else:
            msg = f"Lỗi khi gọi AI: {type(e).__name__}. Thử lại."
        return {"ok": False, "error": msg}


# ---------------------------------------------------------------- proxy pool
# PROXY_FILE tính lúc dùng (xem _dp) — Path đóng băng lúc import là lý do
# proxies.json rơi vào data/ thật của user khi test chạy trên bản sao.
PROXY_FILE = DATA_DIR / "proxies.json"
_ORIG["PROXY_FILE"] = PROXY_FILE


def _mask(proxy: str) -> str:
    """'http://user:pass@h:1' -> 'http://user:***@h:1' để hiện UI/log.

    KHÔNG urlparse: `u.port` ném ValueError khi cổng hỏng ("http://u:pass@h:99999")
    và nhánh except trả NGUYÊN chuỗi ⇒ mật khẩu proxy ra thẳng UI (proxyMasked).

    Che theo dấu "@" CUỐI CÙNG: regex cũ (`[^:@/]*:[^@/]*@`) không match
    "http://u@:pw@h:8080" ⇒ không có group ⇒ mật khẩu LỘ THẲNG ra UI/log.
    """
    if not proxy:
        return ""
    s = str(proxy).strip()
    m = re.match(r"^([a-z0-9+.\-]*://)?(.*)$", s, re.I)
    scheme, rest = (m.group(1) or ""), m.group(2)
    at = rest.rfind("@")
    if at <= 0:
        return s
    userinfo, host = rest[:at], rest[at + 1:]
    if not host:
        return s
    u, sep, _pw = userinfo.rpartition(":")
    masked = (u + ":***") if sep else userinfo   # không có ':' ⇒ chỉ có tên, không có mật khẩu
    return scheme + masked + "@" + host


# Nhận diện 1 dòng proxy ở nhiều định dạng người ta hay dán vào.
_RE_PROXY_URL = re.compile(r"^(https?|socks5h?|socks4a?)://", re.I)


def _proxy_auth_header(user: str, pw: str) -> str:
    import base64
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")


class _TunnelProxyAuth(urllib.request.BaseHandler):
    """Gắn Proxy-Authorization cho MỌI request, kể cả CONNECT tunnel.

    Vì sao cần: ProxyBasicAuthHandler chỉ trả lời khi server ném 407 ở request
    thường. Với https:// qua proxy, urllib mở CONNECT tunnel TRƯỚC khi có
    request nào -> header auth không được gửi -> luôn 407 "Tunnel connection
    failed". Nhưng `AbstractHTTPHandler.do_open` có chuyển
    `Proxy-Authorization` (đặt dạng _unredirected_) sang tunnel headers,
    nên chỉ cần add_unredirected_header là xong.
    """

    handler_order = 100            # chạy trước handler mở kết nối

    def __init__(self, user: str, pw: str) -> None:
        self._hdr = _proxy_auth_header(user, pw)

    def _add(self, req):
        req.add_unredirected_header("Proxy-Authorization", self._hdr)
        return req

    def http_request(self, req):
        return self._add(req)

    def https_request(self, req):
        return self._add(req)


def _is_hostport(s: str) -> bool:
    if s.startswith("["):                  # IPv6: [::1]:8080
        m = re.fullmatch(r"\[([0-9a-fA-F:.]+)\]:(\d{1,5})", s)
        return bool(m) and 0 < int(m.group(2)) < 65536
    if ":" not in s:
        return False
    host, _, port = s.rpartition(":")
    # `":" not in host`: "user:pass:1.2.3.4:8080" cũng khớp phần đuôi ":8080" ⇒
    # trả NGUYÊN chuỗi làm host ⇒ URL rác mất user:pass. Để nhánh 4 phần
    # (len(bits)==4) xử lý đúng dạng đó.
    return bool(host) and ":" not in host and port.isdigit() and 0 < int(port) < 65536


def parse_proxy_line(line: str) -> str:
    """Chuẩn hoá 1 dòng thành URL proxy. Trả '' nếu không nhận ra.

    Hỗ trợ:
      host:port              -> http://host:port
      user:pass@host:port    -> http://user:pass@host:port
      host:port:user:pass    -> http://user:pass@host:port   (kiểu hay dán)
      user:pass:host:port    -> http://user:pass@host:port
      scheme://...           -> giữ nguyên
      host:port user:pass    -> http://user:pass@host:port
    """
    s = (line or "").strip().strip('"').strip("'")
    if not s or s.startswith(("#", "//")):
        return ""
    # One proxy per line: commas/semicolons/pipes are never part of documented
    # proxy formats. Reject before credential parsing to avoid merging entries.
    if any(c in s for c in ",;|"):
        return ""
    # Scheme LẠ (socks9://, ftp://, file://) phải bị loại NGAY. Trước đây rơi
    # xuống nhánh "host:port:user:pass" và bị nuốt thành URL RÁC
    # ("http://socks9://1.2.3.4:1080") ⇒ lọt vào kho proxy ⇒ gán cho tài
    # khoản ⇒ mọi request trả "ERR cấu hình proxy".
    _m = re.match(r"^([A-Za-z0-9+.\-]*)://", s)
    if _m and _m.group(1).lower() not in ("http", "https", "socks4", "socks4a",
                                          "socks5", "socks5h"):
        return ""
    if _RE_PROXY_URL.match(s):
        # "http://" trần / "http://h" (không cổng) vẫn lọt vào kho rồi được gán
        # cho tài khoản ⇒ mọi request trả ERR cấu hình proxy. Đòi phải có host
        # VÀ cổng hợp lệ (urlparse ném ValueError cho cổng rác / netloc rác).
        from urllib.parse import urlparse as _up
        try:
            _pu = _up(s)
            if not _pu.hostname or _pu.port is None:
                return ""
        except Exception:
            return ""
        return s
    # "host:port user:pass" (cách nhau khoảng trắng / tab)
    parts = s.split()
    if len(parts) == 2 and _is_hostport(parts[0]) and ":" in parts[1] \
            and not _is_hostport(parts[1]):
        # parts[1] = "user:pass". Nếu nó CŨNG là host:port ⇒ dòng chứa 2 proxy
        # ⇒ từ chối (mỗi dòng 1 proxy) thay vì gộp thành 1 proxy hỏng.
        return f"http://{parts[1]}@{parts[0]}"
    if len(parts) > 1:
        # "1.2.3.4:8080 5.6.7.8:9090" = 2 proxy trên 1 dòng ⇒ TỪ CHỐI. Trước đây
        # rơi xuống `_is_hostport(s)` và nuốt cả chuỗi (kèm khoảng trắng) thành
        # 1 URL rác ⇒ lọt vào kho ⇒ mọi request trả "ERR cấu hình proxy".
        return ""
    if "@" in s:
        cred, host = s.rsplit("@", 1)
        return f"http://{cred}@{host}" if _is_hostport(host) else ""
    if _is_hostport(s):                    # gồm cả IPv6 [::1]:8080
        return f"http://{s}"
    bits = s.split(":")
    if len(bits) == 2 and _is_hostport(s):
        return f"http://{s}"
    if len(bits) == 4:
        a, b, c, d = bits
        if b.isdigit():                    # host:port:user:pass
            return f"http://{c}:{d}@{a}:{b}"
        if d.isdigit():                    # user:pass:host:port
            return f"http://{a}:{b}@{c}:{d}"
    return ""


def _pid(url: str) -> str:
    import hashlib
    return "px_" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


class ProxyPool:
    """Kho proxy dùng chung. Mỗi tài khoản trỏ tới 1 proxy trong pool (hoặc IP máy)."""

    def __init__(self) -> None:
        raw = _read_json(_dp("PROXY_FILE", "proxies.json"), [])
        self.items: list[dict[str, Any]] = raw if isinstance(raw, list) else []
        self._fix()

    def _fix(self) -> None:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for it in self.items:
            if not isinstance(it, dict):
                continue
            url = it.get("url")
            if not isinstance(url, str):
                continue          # url so/null/thiéu => bo qua, khong .strip() len int
            url = url.strip()
            if not url or url in seen:
                continue
            seen.add(url)
            used = it.get("usedBy")
            out.append({
                "id": it.get("id") or _pid(url),
                "url": url,
                "label": it.get("label") or "",
                "alive": it.get("alive"),          # None = chưa test
                "ip": it.get("ip") or "",
                "error": it.get("error") or "",
                # checkedAt sửa tay thành "hôm qua" ⇒ phép `-(...)` trong pick()
                # ném TypeError; usedBy thành số ⇒ len() ném. Ép kiểu tại cửa.
                "checkedAt": it.get("checkedAt") if isinstance(it.get("checkedAt"), (int, float)) else 0,
                "usedBy": [str(x) for x in used] if isinstance(used, list) else [],
            })
        self.items = out

    def save(self) -> None:
        with _lock:
            # ponytail: pool rỗng + file CHƯA có ⇒ không ghi. Ghi `[]` chỉ đẻ ra
            # proxies.json rác trong data/ (đã xảy ra thật: một probe gọi
            # remove() trên pool rỗng, PROXY_FILE trỏ vào data/ thật ⇒ file
            # 2 byte xuất hiện). Muốn "xoá sạch proxy" thì file đã tồn tại rồi.
            if not self.items and not _dp("PROXY_FILE", "proxies.json").exists():
                return
            _write_json(_dp("PROXY_FILE", "proxies.json"), self.items)

    # ---------- thêm / xoá
    def add_many(self, text: str) -> dict[str, Any]:
        added, skipped, bad = 0, 0, []
        have = {it["url"] for it in self.items}
        for line in (text or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            url = parse_proxy_line(line)
            if not url:
                bad.append(line[:60])
                continue
            if url in have:
                skipped += 1
                continue
            have.add(url)
            self.items.append({"id": _pid(url), "url": url, "label": "", "alive": None,
                               "ip": "", "error": "", "checkedAt": 0, "usedBy": []})
            added += 1
        if added:
            self.save()
        return {"added": added, "skipped": skipped, "bad": bad, "total": len(self.items)}

    def remove(self, pid: str) -> dict[str, Any]:
        n = len(self.items)
        self.items = [i for i in self.items if i["id"] != pid]
        if len(self.items) != n:
            self.save()
            return {"ok": True, "removed": True}
        return {"ok": False, "error": "không thấy proxy"}

    def get(self, pid: str) -> dict[str, Any]:
        return next((i for i in self.items if i["id"] == pid), {})

    def url_of(self, pid: str) -> str:
        return self.get(pid).get("url", "")

    def by_url(self, url: str) -> dict[str, Any]:
        return next((i for i in self.items if i["url"] == url), {})

    # ---------- kiểm tra song song
    def test_all(self, only_ids: list[str] | None = None,
                 workers: int = 8, timeout: int = 15) -> dict[str, Any]:
        from concurrent.futures import ThreadPoolExecutor
        targets = [i for i in self.items if (only_ids is None or i["id"] in only_ids)]
        if not targets:
            return {"ok": True, "tested": 0, "alive": 0, "items": self.describe()}

        def one(it):
            r = check_proxy(it["url"], timeout=timeout)
            it["alive"] = bool(r.get("ok"))
            it["ip"] = r.get("ip", "")
            it["error"] = "" if r.get("ok") else str(r.get("error", ""))[:160]
            it["checkedAt"] = int(time.time())

        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(targets)))) as ex:
            list(ex.map(one, targets))
        self.save()
        alive = sum(1 for i in targets if i.get("alive"))
        return {"ok": True, "tested": len(targets), "alive": alive,
                "items": self.describe()}

    # ---------- cấp phát
    def pick(self, exclude: list[str] | None = None) -> dict[str, Any]:
        """Chọn proxy ít tài khoản dùng nhất, ưu tiên proxy còn sống."""
        ex = set(exclude or [])
        cands = [i for i in self.items if i["id"] not in ex]
        if not cands:
            return {}
        best = min(cands, key=lambda i: (i.get("alive") is False,
                                         len(i.get("usedBy") or []),
                                         -(i.get("checkedAt") or 0)))
        return self._safe(best)

    def describe(self) -> list[dict[str, Any]]:
        return [self._safe(i) for i in self.items]

    @staticmethod
    def _safe(i: dict[str, Any]) -> dict[str, Any]:
        return {**{k: v for k, v in i.items() if k != "url"},
                "masked": _mask(i["url"]),
                "scheme": i["url"].split("://")[0]}

    # ---------- đồng bộ usedBy từ danh sách tài khoản
    def sync_usage(self, accounts: list[dict[str, Any]]) -> None:
        use: dict[str, list[str]] = {i["url"]: [] for i in self.items}
        for a in accounts:
            u = str(a.get("proxy") or "").strip()
            if u in use:
                use[u].append(a.get("id", ""))
        changed = False
        for i in self.items:
            if i.get("usedBy") != use[i["url"]]:
                i["usedBy"] = use[i["url"]]
                changed = True
        if changed:
            self.save()
