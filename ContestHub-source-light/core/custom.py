"""
ContestHub — lưu các cuộc thi người dùng tự thêm từ kết quả quét.

File: data/contests.json — danh sách {key, name, url, notes, addedAt}
Khi khởi động, app_web.py gọi `load()` rồi `contests.register_added()`
để các mục này lại xuất hiện trong danh sách.
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any
from urllib.parse import urlparse

from pathlib import Path

from . import store as _store
from .store import _read_json, _write_json, _json_ok

FILE = _store.DATA_DIR / "contests.json"
BAK = _store.DATA_DIR / "contests.json.bak"
_ORIG = {"FILE": FILE, "BAK": BAK}


def _dp(name: str, fname: str) -> Path:
    """Path tính tại LÚC DÙNG theo store.DATA_DIR hiện hành.

    FILE/BAK đóng băng lúc import ⇒ đổi DATA_DIR (test trên bản sao) vẫn ghi
    vào data/ thật của user. Gán đè trực tiếp (test) vẫn thắng.
    """
    cur = globals().get(name)
    if isinstance(cur, Path) and _ORIG.get(name, cur) != cur:
        return cur
    return _store.DATA_DIR / fname

# Khoá toàn bộ chuỗi đọc→kiểm tra→ghi. Nếu không, 2 lần thêm song song đều
# đọc cùng 1 danh sách rồi ghi đè lên nhau → mất dữ liệu.
_lock = threading.RLock()


def _norm_url(u: str) -> str:
    """Chuẩn hoá để SO TRÙNG: giữ scheme + host + path + QUERY, bỏ fragment.

    GIỮ query vì nhiều cổng dùng query để phân biệt cuộc thi/kỳ
    (`/thi?k=1` vs `/thi?k=2` là 2 cuộc thi khác nhau). Bỏ query sẽ nuốt
    mất 1 trong 2.
    """
    if not isinstance(u, str):
        return ""
    u = u.strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    p = urlparse(u)
    q = ("?" + p.query) if p.query else ""
    return f"{p.scheme}://{p.netloc}{p.path}{q}".rstrip("/").lower()


def _full_url(u: str) -> str:
    """URL ĐẦY ĐỦ để mở trang — giữ nguyên query (trang phân biệt cuộc thi bằng query)."""
    if not isinstance(u, str):
        return ""                    # url sửa tay / JS gửi số,list,dict
    u = u.strip()
    if not u:
        return ""
    if not u.startswith(("http://", "https://")):
        u = "https://" + u
    return u


def _read_items() -> tuple[str, list]:
    """Đọc contests.json mà KHÔNG tự ý ghi đè dữ liệu.

    Trả (trạng thái, items):
      "ok"      — parse được, items là list (có thể rỗng)
      "wrong"   — JSON hợp lệ nhưng KHÔNG phải list ⇒ không dùng được làm danh sách
      "corrupt" — bytes/JSON hỏng ⇒ KHÔNG được coi là "danh sách rỗng" rồi ghi đè
      "locked"  — file đang bị giữ ⇒ không đụng vào
    """
    state, data = _store._read_state(_dp("FILE", "contests.json"))
    if state == "missing":
        return "ok", []
    if state == "locked":
        return "locked", []
    if state == "corrupt":
        return "corrupt", []
    if not isinstance(data, list):
        return "wrong", []
    return "ok", [i for i in data if isinstance(i, dict)]


def _restore_from_bak() -> list | None:
    """Khôi phục danh sách từ .bak. Trả None nếu .bak không dùng được."""
    bak = _dp("BAK", "contests.json.bak")
    try:
        if not bak.exists():
            return None
        d = json.loads(bak.read_text(encoding="utf-8"))
        if not isinstance(d, list):
            return None
        return [i for i in d if isinstance(i, dict)]
    except Exception:
        return None


def load() -> list[dict[str, Any]]:
    # ĐỌC TRONG LOCK: _write_json ghi thẳng vào FILE, nếu đọc đúng lúc đang ghi
    # thì _read_json gặp JSON hỏng → trả [] → UI hiện danh sách rỗng oan.
    with _lock:
        raw = _read_json(_dp("FILE", "contests.json"), [])
    items = raw if isinstance(raw, list) else []
    out, seen = [], set()
    for it in items:
        try:
            if not isinstance(it, dict):
                continue
            url = _full_url(str(it.get("url") or ""))
            if not url:
                continue
            key = str(it.get("key") or "").strip()
            if not key:
                continue
            norm = _norm_url(url)
            if norm in seen:                 # trùng URL -> giữ 1
                continue
            seen.add(norm)
            out.append({"key": key, "name": it.get("name") or key, "url": url,
                        "notes": it.get("notes") or "", "addedAt": it.get("addedAt") or 0})
        except Exception:
            # 1 entry hỏng KHÔNG được làm hỏng cả danh sách
            continue
    return out


def save(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Ghi file, luôn giữ 1 bản .bak. Trả {ok} hoặc {ok:False,error}.

    Bản .bak là mạng lưới an toàn: nếu một lần ghi nhầm làm file thành rỗng
    (vd xoá nhầm), khôi phục lại được trong 1 giây.
    """
    with _lock:
        try:
            f = _dp("FILE", "contests.json")
            b = _dp("BAK", "contests.json.bak")
            # CHỈ chép .bak khi file hiện tại parse được VÀ là list. File hỏng
            # đè lên .bak tốt = mất bản cứu DUY NHẤT.
            if f.exists() and f.stat().st_size > 2 and _json_ok(f, list):
                b.parent.mkdir(parents=True, exist_ok=True)
                b.write_bytes(f.read_bytes())
        except Exception:
            pass
        try:
            _write_json(_dp("FILE", "contests.json"),
                        items if isinstance(items, list) else [])
            return {"ok": True}
        except Exception as e:
            # đĩa đầy / file read-only / antivirus giữ handle → phải BÁO cho
            # user biết là KHÔNG lưu được, đừng để user tưởng đã thêm/xoá xong
            return {"ok": False, "error": f"không ghi được file: {type(e).__name__}: {e}"}


def restore_backup() -> dict[str, Any]:
    """Khôi phục data/contests.json từ bản .bak.

    Ghi THẲNG, KHÔNG qua save() — save() sẽ chép file hỏng đè lên .bak tốt,
    đúng lúc cần nhất lại mất bản sao.
    """
    with _lock:
        bak = _dp("BAK", "contests.json.bak")
        if not bak.exists():
            return {"ok": False, "error": "không có bản .bak"}
        try:
            # KHÔNG dùng _read_json cho .bak: nó quarantine (đổi tên) file hỏng,
            # và trả fallback — dùng [] thì .bak hỏng bị "khôi phục" thành danh
            # sách rỗng, ghi đè file đang tốt mà vẫn báo ok:True.
            items = json.loads(bak.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                return {"ok": False, "error": "bản .bak hỏng, không khôi phục được"}
            # ghi THẲNG, không qua save() — save() chép FILE (đang hỏng) đè lên
            # .bak tốt, đúng lúc cần nhất lại mất bản sao
            _write_json(_dp("FILE", "contests.json"), items)
            return {"ok": True, "count": len(items)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def add(name: str, url: str, notes: str = "", key: str = "") -> dict[str, Any]:
    """Thêm 1 cuộc thi. Trả {ok, item} hoặc {ok:False, error}."""
    from .contests import REGISTRY, _slugify_key
    u = _full_url(url)
    if not u:
        return {"ok": False, "error": "thiếu địa chỉ trang"}
    with _lock:
        # đọc file THÔ, không đi qua load() — load() lọc trùng URL nên
        # save() sẽ ghi đè và làm MẤT các entry bị lọc
        state, items = _read_items()
        if state == "locked":
            return {"ok": False, "error": "file cuộc thi đang bị ứng dụng khác giữ "
                                          "— đã dừng để không mất dữ liệu"}
        if state in ("corrupt", "wrong"):
            restored = _restore_from_bak()
            if restored is not None:
                # .bak còn tốt ⇒ khôi phục rồi thêm. Ghi THẲNG (không qua save()
                # để không đè .bak tốt bằng file đang hỏng).
                items = restored
                _write_json(_dp("FILE", "contests.json"), items)
            else:
                # Không cứu được ⇒ CÁCH LY file hỏng (giữ bytes cho user) rồi
                # ghi danh sách mới. Không coi file hỏng là "danh sách rỗng"
                # rồi ghi đè — như vậy mất dấu vết dữ liệu cũ.
                _store._quarantine(_dp("FILE", "contests.json"))
                items = []
        norm = _norm_url(u)
        for i in items:
            if _norm_url(str(i.get("url") or "")) == norm:
                return {"ok": False, "error": "trang này đã có trong danh sách",
                        "key": i.get("key", "")}
        k = (key or _slugify_key(u)).strip()
        if not k:
            return {"ok": False, "error": "không tạo được mã cho cuộc thi"}
        # đảm bảo key KHÔNG trùng: tăng hậu tố đến khi chưa tồn tại. Trước đây
        # chỉ thử 1 lần `k_<len+1>` nên nếu key đó đã có (sau khi xoá mục khác)
        # thì tạo ra 2 mục CÙNG key → remove(key) xoá cả 2.
        base, n = k, 1
        while any(i.get("key") == k for i in items) or k in REGISTRY:
            n += 1
            k = f"{base}_{n}"
        item = {"key": k, "name": (name or u).strip()[:140], "url": u,
                "notes": (notes or "").strip()[:300], "addedAt": int(time.time())}
        items.append(item)
        w = save(items)
        if not w.get("ok"):
            return w
        return {"ok": True, "item": item}


def remove(key: str) -> dict[str, Any]:
    with _lock:
        # đọc file THÔ — không đi qua load() (load() lọc trùng URL, save() sẽ
        # xoá vĩnh viễn những entry bị lọc)
        state, items = _read_items()
        if state == "locked":
            return {"ok": False, "error": "file cuộc thi đang bị ứng dụng khác giữ "
                                          "— đã dừng để không mất dữ liệu"}
        if state in ("corrupt", "wrong"):
            restored = _restore_from_bak()
            if restored is None:
                return {"ok": False, "error": "file cuộc thi bị hỏng, bản .bak cũng hỏng "
                                              "— không xoá để tránh mất dữ liệu"}
            items = restored
        n = len(items)
        items = [i for i in items if i.get("key") != key]
        if len(items) == n:
            return {"ok": False, "error": "không thấy cuộc thi này"}
        w = save(items)
        if not w.get("ok"):
            return w
        return {"ok": True, "removed": key}
