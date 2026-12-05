"""
ContestHub — pywebview app: bọc core/store + core/contests thành JS API.
Chạy: pythonw app_web.py   (hoặc 1-ContestHub.bat)
"""
from __future__ import annotations

import json
import os
import sys
import threading
import traceback
from pathlib import Path
from typing import Any

import sys as _sys
if getattr(_sys, "frozen", False):
    # đang chạy từ .exe (PyInstaller): UI nhúng trong _MEIPASS, nhưng DATA phải
    # nằm CẠNH file .exe để bản mới không ghi đè tài khoản/mật khẩu đã lưu
    RES_DIR = Path(getattr(_sys, "_MEIPASS", Path(_sys.executable).parent))
    BASE = Path(_sys.executable).resolve().parent
else:
    RES_DIR = Path(__file__).resolve().parent
    BASE = RES_DIR
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(RES_DIR))

# ---- LOG FILE: bản .exe build --windowed nên không có console; lỗi Python
# chết lúc import (vd thiếu WebView2) = màn hình trắng IM LẶNG. Ghi log ra
# file cạnh .exe để người dùng xem được và gửi cho mình.
LOG_FILE = BASE / "app.log"
_LOG_MAX = 1024 * 1024      # trần app.log: quá 1 MB thì cắt bỏ phần cũ


def _log(msg: str) -> None:
    try:
        import datetime
        # trần dung lượng: lỗi lặp lại (trang thi sập + vòng lặp refresh) làm
        # app.log phình vô hạn cạnh .exe. Cắt bỏ phần cũ khi vượt trần.
        try:
            if os.path.getsize(LOG_FILE) > _LOG_MAX:
                with open(LOG_FILE, "w", encoding="utf-8"):
                    pass
        except OSError:
            pass
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except Exception:
        pass


try:
    import webview  # noqa: E402
except Exception as _wv:
    _log("IMPORT webview THAT BAI:\n" + traceback.format_exc())
    raise
# KHÔNG log "Khoi dong" ở đây: mọi test/probe import app_web đều ghi vào app.log
# THẬT của user. Dòng này chỉ có nghĩa khi thật sự chạy app — xem main().

from core.contests import (REGISTRY, all_contests, get_contest,  # noqa: E402
                           register_added)
from core.store import (CFG_FILE, DATA_DIR, ProxyPool, Session, Store,  # noqa: E402
                        ai_complete, ai_models, check_proxy, _mask as _mask_proxy)

_store = Store()
_pool = ProxyPool()
# nạp lại các cuộc thi người dùng đã thêm từ kết quả quét
try:
    from core import custom as _custom
    _added = _custom.load()
    if _added:
        register_added(_added)
except Exception:
    _added = []
_sessions: dict[str, Session] = {}     # account_id -> Session (giữ cookie)
_sess_lock = threading.Lock()          # _sessions bị thread nền (discover/status)
                                       # thêm key trong khi chỗ khác duyệt -> RuntimeError
_status_cache: dict[str, Any] = {}     # {data: {key: status}, at: epoch}
_rounds_cache: dict[str, Any] = {}     # {key: [rounds]} — kỳ dò được, cho form tài khoản
_scan_cache: dict[str, Any] = {}       # {data: kết quả quét, at: epoch}
_window = None
_lock_sock = None       # socket giữ cổng 19924 — xem main()


def _user_msg(e: BaseException) -> str:
    """Dịch exception kỹ thuật sang câu người dùng hiểu được.

    Trước đây UI hiện nguyên `HTTPError: 500`, `KeyError: 'quizz'` — người dùng
    không biết sửa ở đâu. Trả câu tiếng Việt kèm mã lỗi ngắn để còn tra.
    """
    import urllib.error as _uerr
    name = type(e).__name__
    s = str(e)
    low = s.lower()

    if isinstance(e, _uerr.HTTPError):
        code = getattr(e, "code", 0)
        if code in (401, 403):
            return "Trang thi từ chối đăng nhập — kiểm tra lại SĐT/email và mật khẩu."
        if code == 404:
            return "Không tìm thấy trang bài thi — trang đã đổi đường dẫn hoặc kỳ thi đã đóng."
        if code == 429:
            return "Trang thi đang giới hạn truy cập — chờ vài phút rồi thử lại."
        if code >= 500:
            return f"Máy chủ trang thi đang lỗi ({code}) — thử lại sau."
        return f"Trang thi trả lỗi {code}."
    if isinstance(e, (TimeoutError,)) or "timed out" in low or "timeout" in low:
        return "Hết thời gian chờ trang thi — mạng chậm hoặc trang đang quá tải. Thử lại."
    if isinstance(e, _uerr.URLError) or "getaddrinfo" in low or "name resolution" in low \
            or "connection refused" in low or "connectionreseterror" in low:
        return "Không kết nối được tới trang thi — kiểm tra mạng hoặc proxy của tài khoản."
    if isinstance(e, KeyError):
        return ("Trang thi đã đổi cấu trúc, app chưa đọc được dữ liệu "
                f"(thiếu khoá {s}). Cần cập nhật bộ xử lý cho cuộc thi này.")
    if isinstance(e, (ValueError, IndexError)):
        return "Dữ liệu trang thi trả về không đúng định dạng — trang có thể vừa đổi cấu trúc."
    if isinstance(e, PermissionError):
        return "Không ghi được file dữ liệu — file đang bị khoá hoặc ổ đĩa đầy."
    if isinstance(e, MemoryError):
        return "Máy hết bộ nhớ — đóng bớt ứng dụng khác rồi thử lại."
    return f"Lỗi khi xử lý: {name}. Thử lại, nếu vẫn lỗi thì báo kèm mã này."


def _err(e: BaseException, full: bool = False) -> dict:
    """Dict lỗi chuẩn cho UI: `msg` tiếng Việt (+ `tb` nếu cần debug)."""
    d = {"ok": False, "msg": _user_msg(e)}
    # UI đọc `r.error` ở 6 chỗ (app.js:287,599,1477,1496,1619,1636) còn backend
    # trước đây chỉ trả `msg` ⇒ toast chung chung, mất câu "file đang bị khoá".
    # Trả CẢ HAI thay vì sửa từng chỗ ghi: 1 dòng, không đụng ui/.
    d["error"] = d["msg"]
    if full:
        d["tb"] = traceback.format_exc()[-800:]
    # ghi ra app.log để bản .exe (không console) vẫn có dấu vết khi lỗi
    try:
        _log("LOI: " + type(e).__name__ + ": " + str(e) + "\n"
             + traceback.format_exc()[-600:])
    except Exception:
        pass
    return d


def _account(acc_id: str) -> dict:
    for a in _store.accounts:
        if a.get("id") == acc_id:
            return a
    return {}


def _acc_proxy(a: dict | None) -> str:
    """Proxy của 1 tài khoản — CHỈ dùng khi nó là chuỗi.

    accounts.json sửa tay ⇒ "proxy": [] ⇒ `.strip()` ném AttributeError RA KHỎI
    Api (login/open_attempt/submit gọi _session TRƯỚC try) ⇒ JS chỉ thấy
    promise reject câm, nút chết im lặng.
    """
    p = (a or {}).get("proxy")
    return p.strip() if isinstance(p, str) else ""


def _session(acc_id: str) -> Session:
    """Session riêng theo tài khoản — proxy cấu hình ở tài khoản nào thì dùng proxy đó."""
    acc = _account(acc_id)
    proxy = _acc_proxy(acc)
    key = f"{acc_id}|{proxy}"
    with _sess_lock:
        if key not in _sessions:
            _sessions[key] = Session(proxy)
        return _sessions[key]


def _candidates(key: str) -> list[tuple[dict, Session]]:
    """Các tài khoản của 1 cuộc thi + Session riêng, tài khoản ĐẦU tiên trước.

    Trước đây card chỉ xét `next(...)` = tài khoản đầu tiên trong accounts.json:
    2 tài khoản BHTG, cái đầu sai mật khẩu ⇒ card đỏ vĩnh viễn dù cái thứ 2
    đăng nhập được. Không có tài khoản nào thì trả 1 cặp rỗng (adapter vẫn dò
    được bằng khách).
    """
    out = []
    for a in list(_store.accounts):
        if a.get("contest") == key:
            out.append((a, _session(a["id"]) if a.get("id") else Session("")))
    return out or [({}, Session(""))]


def _first_ok(key: str, call, until=None) -> dict:
    """Gọi `call(adapter)` cho từng tài khoản tới khi 1 cái trả ok; giữ lỗi đầu.

    `until` (time.monotonic) chặn thử tài khoản thứ 2,3 khi đã hết ngân sách —
    mỗi tài khoản là 1 lần POST login, BHTG throttle ~9 lần/vài giây.
    """
    import time as _t
    first = None
    for acc, s in _candidates(key):
        if first is not None and until is not None and _t.monotonic() >= until:
            break
        # ngân sách còn lại đi XUỐNG từng request: adapter nối 4 request 30s
        # = 90s, không có hạn tổng thì trang thi nhận TCP mà không trả lời
        # làm cả thao tác treo.
        # Hạn nằm trong THREADING.LOCAL của Session (core/store.py) ⇒ mỗi
        # thread có hạn riêng ⇒ 2 thao tác song song trên CÙNG tài khoản không
        # đè hạn của nhau. Trước đây hạn là thuộc tính chung của Session +
        # save/restore mốc cũ ⇒ thread sau ghi lại mốc đã lỗi thời ⇒ session
        # bị đầu độc vĩnh viễn (mọi request sau trả ngay "hết thời gian chờ
        # trang thi" mà không chạm mạng, không tự hồi phục).
        if until is not None:
            s.deadline = until
        try:
            r = call(get_contest(key, s, acc))
        except Exception as e:
            r = {"ok": False, "detail": _user_msg(e)[:160]}
        finally:
            if until is not None:
                s.deadline = 0.0
        if not isinstance(r, dict):
            r = {"ok": False, "detail": "kết quả dò không đúng định dạng"}
        if r.get("ok"):
            return r
        first = first or r
    return first or {"ok": False, "detail": ""}


def _save_submitted(acc: dict, attempt: Any, answers: Any, r: dict) -> None:
    """Lưu 1 bản nộp bài vào `data/submitted/` — không có thì mất sạch kết quả.

    Trước đây `Api.submit` trả về kết quả rồi BỎ ⇒ không có dấu vết bài đã nộp
    (điểm, đáp án, thời điểm) để user xem lại hay đối chiếu.

    - đường dẫn tính LÚC DÙNG theo `store.DATA_DIR` hiện hành (test/probe đổi
      DATA_DIR thì không đụng data/ thật của user);
    - KHÔNG ghi mật khẩu: `acc` bỏ field `password`/`pwd` trước khi ghi;
    - lỗi ghi file KHÔNG được làm hỏng nộp bài ⇒ nuốt + ghi log.
    """
    import re as _re
    import time as _t
    try:
        from core import store as _st
        d = _st.DATA_DIR / "submitted"
        fresh = not d.exists()
        d.mkdir(parents=True, exist_ok=True)
        if fresh:
            # thư mục MỚI ⇒ khoá quyền đọc (như data/). _restrict dùng chmod
            # 0600 — với thư mục, POSIX cần bit execute để vào được ⇒ 0700.
            _st._restrict(d)
            try:
                os.chmod(d, 0o700)
            except Exception:
                pass
        key = _re.sub(r"[^A-Za-z0-9_.-]", "_",
                      str((acc or {}).get("contest") or "contest")) or "contest"
        # mili-giây để 2 lần nộp trong cùng giây không đè nhau
        stamp = _t.strftime("%Y%m%d-%H%M%S") + "-%03d" % int((_t.time() % 1) * 1000)
        safe = {k: v for k, v in (acc or {}).items()
                if k not in ("password", "pwd", "pass")}
        payload = {"at": _t.strftime("%Y-%m-%d %H:%M:%S"),
                   "account": safe, "attempt": attempt,
                   "answers": answers, "result": r}
        _st._write_json(d / f"{key}_{stamp}.json", payload)
    except Exception as e:
        # nộp xong mà crash vì ghi file thì tệ hơn không ghi
        _log("LOI ghi data/submitted: %s: %s" % (type(e).__name__, e))


def _norm_proxy(s: str) -> str:
    """Chuẩn hoá 1 dòng proxy; '' nếu không phải proxy dùng được.

    assign_proxy trước đây nhận RÁC và trả ok:True: "khong-phai-proxy",
    "127.0.0.1", "http://", "socks9://x", "http://u:p@h:99999" đều được ghi
    vào accounts.json ⇒ mọi request của tài khoản đó trả ERR cấu hình proxy.
    """
    from core.store import parse_proxy_line
    from urllib.parse import urlparse
    url = parse_proxy_line(str(s or ""))
    if not url:
        return ""
    u = urlparse(url)
    if (u.scheme or "").lower() not in ("http", "https", "socks4", "socks4a",
                                        "socks5", "socks5h"):
        return ""
    try:
        port = u.port              # ném ValueError khi port > 65535 / không phải số
    except ValueError:
        return ""
    if not u.hostname or port is None or not 0 < port < 65536:
        return ""
    return url


def _safe_cfg(cfg) -> dict:
    """Không trả API key cho UI; blank providerPatch phải giữ key cũ."""
    import copy
    out = copy.deepcopy(cfg if isinstance(cfg, dict) else {})
    p = out.get("provider")
    if isinstance(p, dict):
        p["hasApiKey"] = bool(p.get("api_key"))
        p["api_key"] = ""
    return out


class Api:
    # ---------------- cấu hình
    def get_config(self):
        return {"ok": True, "config": _safe_cfg(_store.cfg)}

    def save_config(self, patch):
        try:
            patch = dict(patch or {})
            # UI chỉ nhận cờ ĐÃ CÓ KEY: ô để trống = KHÔNG đổi key cũ.
            cur = _store.cfg.get("provider")
            cur_key = cur.get("api_key") if isinstance(cur, dict) else ""
            if (isinstance(patch.get("provider"), dict)
                    and not patch["provider"].get("api_key") and cur_key):
                patch["provider"] = dict(patch["provider"])
                patch["provider"].pop("api_key", None)
            cfg = _store.save_cfg(patch)
            return {"ok": True, "config": _safe_cfg(cfg)}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    # ---------------- cuộc thi
    def contests(self):
        try:
            return {"ok": True, "contests": all_contests()}
        except Exception as e:
            return {**_err(e), "contests": []}

    def refresh_contests(self, force=True):
        """Làm mới: dò kỳ/tuần đang chạy của TỪNG cuộc thi + hạn mới.

        - trả `rounds` cho UI đổ vào select kỳ
        - tự điền các trường `auto_fields` (vd ATGT `round`, BHTG `weekNo`)
          vào MỌI tài khoản của cuộc thi đó nếu đang trống hoặc trỏ kỳ đã hết hạn
        """
        import time as _t
        keys = list(REGISTRY)
        disc: dict[str, dict] = {}
        _disc_lock = threading.Lock()
        # ponytail: ngân sách TUYỆT ĐỐI 25s cho 1 lần bấm "Làm mới". Trước đây
        # mỗi request tự có timeout 30s nhưng không gì chặn TỔNG: trang thi nhận
        # TCP mà không trả lời (quá tải) ⇒ BHTG.status() nối 4 request = 90s,
        # refresh = discover(120s) + status(90s) = 180s, JS `await` không bao giờ
        # trả. Trần: adapter vẫn tự quyết timeout từng request; ở đây chỉ chặn
        # thời gian CHỜ thread. Cần ngân sách xuyên xuống adapter thì phải thêm
        # tham số `timeout=` vào discover/status (file core/contests.py).
        end = _t.monotonic() + 25.0

        def one(k):
            # mọi tài khoản của cuộc thi, không chỉ cái đầu (xem _candidates)
            try:
                res = _first_ok(k, lambda c: c.discover(), until=end)
            except Exception as e:
                res = {"ok": False, "rounds": [], "current": "", "filled": {},
                       "detail": _user_msg(e)[:160]}
            # ghi có khoá: thread còn sống sau join(timeout) vẫn có thể ghi
            # vào disc SAU khi vòng lặp đang duyệt → RuntimeError
            with _disc_lock:
                disc[k] = res

        threads = [threading.Thread(target=one, args=(k,), daemon=True) for k in keys]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, end - _t.monotonic()))   # hết ngân sách thì bỏ, không treo
        with _disc_lock:
            done = dict(disc)       # chốt trước khi duyệt/ghi accounts

        filled_counts: dict[str, int] = {}
        filled_errors: dict[str, str] = {}
        for k, d in done.items():
            if not isinstance(d, dict):
                continue
            vals = d.get("filled") or {}
            if not vals or not d.get("ok"):
                continue
            # ROOT CAUSE (race): trước đây sửa trực tiếp `a[f] = v` trên list dùng
            # chung mà không lock. Xem Store.fill_account_fields.
            rounds = [r for r in (d.get("rounds") or []) if isinstance(r, dict)]
            slugs = {r.get("value"): r for r in rounds if r.get("value")}

            def _need(a, vals=vals, slugs=slugs):
                for f, v in vals.items():
                    cur = str(a.get(f) or "").strip()
                    if not cur:
                        return True
                    if f == "round":
                        old = slugs.get(cur)
                        if old is None or old.get("state") == "expired":
                            return True
                    elif f == "weekNo" and cur != str(v):
                        return True
                return False

            def _apply(a, vals=vals):
                return dict(vals) if _need(a) else None

            # MỘT lần ghi accounts.json hỏng (file bị giữ) KHÔNG được làm hỏng
            # CẢ lần làm mới — mỗi cuộc thi báo lỗi riêng, vòng lặp đi tiếp.
            try:
                n = _store.fill_account_fields(k, _apply)
            except Exception as e:
                filled_errors[k] = _user_msg(e)[:160]
                continue
            if n:
                filled_counts[k] = n

        # cập nhật cache kỳ để form tài khoản lấy kỳ MỚI (nếu không, select kỳ
        # vẫn hiện kỳ cũ sau khi bấm "Làm mới")
        # LƯU Ý: chỉ ghi đè khi có rounds — không thì lần dò lỗi mạng sẽ xoá
        # cache tốt (contest_form cũng cố tình KHÔNG cache danh sách rỗng).
        for k, d in done.items():
            if isinstance(d, dict) and d.get("rounds"):
                _rounds_cache[k] = d["rounds"]

        # Trạng thái dựng TỪ `done` — lượt discover đã biết ok/rounds/current/
        # deadline của từng cuộc thi (cùng trang, cùng phiên). Trước đây hàm này
        # xoá cache rồi gọi contests_status(force=True): mỗi lần bấm "Làm mới"
        # đăng nhập BHTG LẦN THỨ HAI, gấp đôi thời gian và ăn vào hạn mức
        # throttle ~9 POST login/vài giây của trang thi.
        statuses: dict[str, dict] = {}
        for k in keys:
            d = done.get(k)
            if not isinstance(d, dict):
                d = {"ok": False, "detail": "không có kết quả"}
            rounds = [r for r in (d.get("rounds") or []) if isinstance(r, dict)]
            cur = next((r for r in rounds if r.get("value") == d.get("current")), None)
            if cur is None and rounds:
                cur = rounds[-1]
            cur = cur or {}
            st = {# `noop`: cuộc thi tự thêm không có adapter → discover() trả ok=True
                  # mà không đọc trang nào. Đếm nó là "làm mới thành công" ⇒ toast
                  # xanh trong khi mọi adapter thật đều chết.
                  "ok": bool(d.get("ok")) and not d.get("noop"),
                  "state": cur.get("state") or "unknown",
                  "deadline": cur.get("deadline") or "",
                  "deadline_text": cur.get("deadline_text") or "",
                  "detail": d.get("detail") or "",
                  "left": d.get("left")}
            st.pop("left") if st["left"] is None else None
            statuses[k] = st
        order = sorted(keys, key=lambda k: (
            {"soon": 0, "active": 1, "expired": 2, "unknown": 3}.get(
                statuses[k].get("state"), 3),
            # ép chuỗi: adapter trả deadline kiểu khác (epoch số) ⇒ so số với
            # chuỗi ném TypeError ⇒ CẢ lần "Làm mới" chết, không chỉ 1 card.
            str(statuses[k].get("deadline") or "9999")))
        _status_cache["data"] = statuses
        _status_cache["at"] = _t.time()
        _status_cache["order"] = order

        # chup SNAPSHOT trong lock: thread con song sau join(timeout) van co
        # the ghi disc[k] -> "dictionary changed size during iteration"
        with _disc_lock:
            snap = dict(disc)
        ok_n = sum(1 for s in statuses.values() if s.get("ok"))
        out = {"ok": ok_n > 0, "statuses": statuses, "order": order,
               "rounds": {k: (v.get("rounds") or []) for k, v in snap.items() if isinstance(v, dict)},
               "current": {k: v.get("current", "") for k, v in snap.items() if isinstance(v, dict)},
               "details": {k: v.get("detail", "") for k, v in snap.items() if isinstance(v, dict)},
               "filled": filled_counts,
               "filled_errors": filled_errors,
               "checkedAt": _status_cache["at"], "now": _status_cache["at"],
               "cached": False, "refreshed": ok_n, "total": len(keys)}
        if ok_n < len(keys):
            # trước đây luôn ok:True ⇒ UI hiện "đã làm mới" xanh trên card chết
            out["msg"] = (f"làm mới {ok_n}/{len(keys)} cuộc thi"
                          + ("" if ok_n else " — kiểm tra mạng hoặc tài khoản"))
        return out

    def contests_status(self, force=False):
        """Hạn chót + trạng thái từng cuộc thi. Chạy song song, cache 5 phút."""
        import time as _t
        now = _t.time()
        cached = _status_cache.get("data")
        if cached and not force and (now - _status_cache.get("at", 0) < 300):
            return {"ok": True, "statuses": cached, "cached": True,
                    "checkedAt": _status_cache.get("at", 0), "now": now,
                    "order": _status_cache.get("order", list(REGISTRY))}
        results: dict[str, dict] = {}
        results_lock = threading.Lock()
        # ngân sách riêng cho lần gọi này — hai người bấm cùng lúc không chia sẻ
        end = _t.monotonic() + 25.0

        def one(key):
            # mọi tài khoản của cuộc thi, không chỉ cái đầu (xem _candidates)
            result = _first_ok(key, lambda c: c.status(), until=end)
            with results_lock:
                results[key] = result
            return result

        # Chụp snapshot: danh sách có thể đổi trong lúc gọi mạng. Thread gốc
        # luôn đợi từng worker chốt kết quả trước khi nộp dữ liệu vào bộ cache.
        keys = list(REGISTRY)
        threads = [threading.Thread(target=one, args=(key,), daemon=True) for key in keys]
        for t in threads:
            t.start()
        for t in threads:
            t.join(max(0.0, end - _t.monotonic()))

        for k in keys:
            results.setdefault(k, {"ok": False, "state": "unknown", "deadline": "",
                                   "detail": "không có kết quả"})
            if not isinstance(results[k], dict):
                # adapter trả về kiểu lạ ⇒ .get() dưới đây nổ, cả danh sách
                # trạng thái mất (grid hiện "đang tải..." mãi)
                results[k] = {"ok": False, "state": "unknown", "deadline": "",
                              "detail": "kết quả không đúng định dạng"}

        # sắp xếp: còn hạn (gần hạn trước) → hết hạn (mới hết trước) → không rõ
        from core.contests import _parse_dt
        order = {"soon": 0, "active": 1, "expired": 2, "unknown": 3}
        keys = sorted(keys, key=lambda k: (
            order.get(results[k].get("state"), 3),
            _parse_dt(results[k].get("deadline")) is None,
            _parse_dt(results[k].get("deadline")) or 0,
        ))
        _status_cache["data"] = results
        _status_cache["at"] = now
        _status_cache["order"] = keys
        # cùng lý do với refresh_contests: toàn bộ fail thì KHÔNG được báo ok
        ok_n = sum(1 for r in results.values() if r.get("ok"))
        out = {"ok": ok_n > 0, "statuses": results, "order": keys,
               "checkedAt": now, "now": now, "cached": False,
               "refreshed": ok_n, "total": len(keys)}
        if ok_n < len(keys):
            out["msg"] = (f"đọc được {ok_n}/{len(keys)} cuộc thi"
                          + ("" if ok_n else " — kiểm tra mạng hoặc tài khoản"))
        return out

    # ---------------- tài khoản
    def accounts(self):
        safe = []
        for a in _store.accounts:
            b = self._public_account(a)
            safe.append(b)
        return {"ok": True, "accounts": safe}

    @staticmethod
    def _public_account(a) -> dict:
        """UI không nhận mật khẩu hay URL proxy thật."""
        b = dict(a or {})
        raw = str(b.get("proxy") or "").strip()
        if b.get("password"):
            b["password"] = "••••••"
            b["hasPassword"] = True
        b["proxyMasked"] = _mask_proxy(raw)
        it = _pool.by_url(raw) if raw else {}
        b["proxy"] = it.get("id", "") if it else ("custom:" if raw else "")
        if raw and not it:
            b["customProxy"] = True
        return b

    def save_account(self, acc):
        try:
            # UI đổi kiểu gửi (chuỗi/số/thảng) ⇒ `dict("x")` ném ValueError /
            # TypeError ra khỏi Api, JS chỉ thấy promise reject câm.
            if not isinstance(acc, dict):
                return {"ok": False, "error": "dữ liệu tài khoản không hợp lệ"}
            a = dict(acc)
            # nếu UI gửi lại dấu • thì giữ mật khẩu cũ
            if a.get("password") == "••••••":
                old = _account(a.get("id") or "")
                a["password"] = old.get("password", "")
            # `contest` là list/dict ⇒ `x not in REGISTRY` ném TypeError
            # (unhashable) ⇒ lỗi chung chung thay vì câu tiếng Việt.
            if not isinstance(a.get("contest"), str) or a.get("contest") not in REGISTRY:
                return {"ok": False, "error": "cuộc thi không hợp lệ"}
            old = _account(a.get("id") or "")
            raw = str(a.pop("proxy_url", "") or "").strip()
            a.pop("customProxy", None)
            a.pop("proxyMasked", None)
            a.pop("hasPassword", None)
            clear_proxy = a.pop("clear_proxy", False) is True
            # UI gửi proxyId. Để trống + clear_proxy mới là xóa proxy.
            pid = str(a.get("proxy") or "").strip()
            if old and not raw and not pid and not clear_proxy and old.get("proxy"):
                a["proxy"] = old["proxy"]
                # Chỉ là proxy cũ đã được khôi phục; không chạm kho.
            if clear_proxy:
                a["proxy"] = ""
            elif raw:
                check = check_proxy(raw)
                if not check.get("ok"):
                    return {"ok": False, "error": "proxy không dùng được — không lưu: "
                                  + str(check.get("error") or "kiểm tra lại")}
                a["proxy"] = raw
            elif pid and pid != "custom:":
                item = _pool.get(pid)
                if not item:
                    return {"ok": False, "error": "proxy trong kho không tồn tại"}
                a["proxy"] = item["url"]
            elif old:
                a["proxy"] = old.get("proxy", "")
            saved = _store.upsert_account(a)
            # xoá cache: sửa mật khẩu/proxy/kỳ xong mà cache còn thì user vẫn
            # thấy "không đăng nhập được" tới 300s
            _status_cache.clear()
            _rounds_cache.pop(a.get("contest") or "", None)
            b = self._public_account(saved)
            return {"ok": True, "account": b}
        except Exception as e:
            return _err(e)

    def delete_account(self, acc_id):
        _gc = _account(acc_id) or {}
        try:
            ok = _store.delete_account(acc_id)
        except Exception as e:
            # ghi accounts.json lỗi (file khoá/ổ read-only) ném ra khỏi Api ⇒
            # JS chỉ thấy promise reject, user không biết vì sao không xoá được
            return {**_err(e), "ok": False}
        _status_cache.clear()
        _rounds_cache.pop(_gc.get("contest") or "", None)
        with _sess_lock:
            dead = [k for k in list(_sessions) if k.startswith(str(acc_id) + "|")]
            for k in dead:
                _sessions.pop(k, None)
        return {"ok": ok}

    # ---------------- thêm cuộc thi từ kết quả quét
    def add_contest_from_scan(self, name, url, notes="", key=""):
        """Thêm 1 trang tìm được vào danh sách chính.

        Chỉ thêm được mục 'theo dõi' (hiện hạn + mở trang thi). Muốn tự động
        làm bài phải viết adapter Python riêng — API trả cờ `auto_supported`.
        """
        try:
            from core import custom
            from core.contests import REGISTRY, register_added
            # JS gửi sai kiểu (số/list/dict) ⇒ custom.add() .strip() ném
            # AttributeError ⇒ user thấy "Lỗi khi xử lý: AttributeError".
            # Ép kiểu ở cửa (như add_proxies/test_proxy đã làm).
            if not isinstance(url, str) or not url.strip():
                return {"ok": False, "error": "thiếu địa chỉ trang"}
            name = name if isinstance(name, str) else str(name or "")
            notes = notes if isinstance(notes, str) else ""
            key = key if isinstance(key, str) else ""
            r = custom.add(name, url, notes, key)
            if not r.get("ok"):
                return r
            it = r["item"]
            skipped = register_added([it])
            if skipped:
                # key đã có trong REGISTRY (race giữa 2 lời gọi API) → file đã
                # lưu nhưng KHÔNG hiện trong danh sách. Báo lỗi thay vì im lặng.
                from core import custom as _c
                _c.remove(it["key"])
                return {"ok": False, "error": "mã cuộc thi đã tồn tại, không thêm được"}
            # xoá cache quét để lần quét sau không còn coi là "đã có"
            _scan_cache.clear()
            _status_cache.clear()
            _rounds_cache.pop(it["key"], None)
            return {"ok": True, "item": it, "auto_supported": False,
                    "contests": all_contests()}
        except Exception as e:
            return _err(e)

    def remove_contest(self, key):
        """Xoá cuộc thi tự thêm. Không cho xoá 3 cuộc thi có adapter."""
        try:
            # REGISTRY.get(key) ném TypeError "unhashable type: 'list'/'dict'"
            # khi JS gửi object/mảng — lỗi thật trong log 11:38:08.
            if not isinstance(key, str) or not key:
                return {"ok": False, "error": "mã kỳ thi không hợp lệ"}
            from core import custom
            from core.contests import REGISTRY
            cls = REGISTRY.get(key)
            if cls is not None and getattr(cls, "persist", False) is not True:
                return {"ok": False, "error": "đây là cuộc thi có adapter sẵn — không xoá được"}
            r = custom.remove(key)
            if r.get("ok"):
                REGISTRY.pop(key, None)
                _status_cache.clear()
                _rounds_cache.pop(key, None)
                for a in list(_store.accounts):
                    if a.get("contest") == key:
                        aid = a.get("id", "")
                        _store.delete_account(aid)
                        # dọn session của tài khoản đã xoá
                        with _sess_lock:
                            dead = [k for k in list(_sessions) if k.startswith(str(aid) + "|")]
                            for sk in dead:
                                _sessions.pop(sk, None)
                # xoá cache quét để lần sau không bị 'bỏ qua'
                _scan_cache.clear()
            return {**r, "contests": all_contests()}
        except Exception as e:
            return _err(e)

    def restore_contests_backup(self):
        """Khôi phục data/contests.json từ bản .bak (khi file chính hỏng).

        KHÔNG có API này thì bản .bak tốt không bao giờ được dùng — user bị
        kẹt với file hỏng dù còn bản cứu.
        """
        try:
            from core import custom
            from core.contests import register_added
            r = custom.restore_backup()
            if not r.get("ok"):
                return r
            register_added(custom.load())
            _scan_cache.clear()
            _status_cache.clear()
            _rounds_cache.clear()
            return {**r, "contests": all_contests()}
        except Exception as e:
            return _err(e)

    # ---------------- quét cuộc thi mới
    def scan_contests(self, use_ai=True, force=False):
        """Quét web tìm cuộc thi mới (không trùng 3 cuộc đã có).

        Cache 15 phút — mỗi lần quét là ~6 lượt tìm kiếm + ~20 lượt tải trang.
        """
        import time as _t
        now = _t.time()
        if (not force) and _scan_cache.get("data") and now - _scan_cache.get("at", 0) < 900:
            d = dict(_scan_cache["data"])
            d["cached"] = True
            d["age"] = int(now - _scan_cache["at"])
            return d
        try:
            from core import scanner
            r = scanner.scan(cfg=_store.cfg, use_ai=bool(use_ai))
            r["cached"] = False
            # KHÔNG cache lần quét THẤT BẠI: cache 15 phút chứa lỗi ⇒ bấm
            # "Quét ngay" trả lại lỗi cũ, user offline bị "Đã quét" giả mãi.
            if r.get("candidates") or not r.get("errors"):
                _scan_cache["data"] = r
                _scan_cache["at"] = now
            return r
        except Exception as e:
            return {**_err(e), "candidates": [], "found": 0, "total": 0,
                    "skipped": [], "errors": [_user_msg(e)], "cached": False}

    # ---------------- proxy
    def test_proxy(self, proxy):
        try:
            if not isinstance(proxy, str):
                return {"ok": False, "error": "proxy phải là chuỗi host:port"}
            r = check_proxy(proxy.strip())
            if r.get("proxy"):
                r["proxy"] = _mask_proxy(r["proxy"])
            return r
        except Exception as e:
            return {**_err(e), "ok": False}

    # ---------------- proxy pool
    def proxies(self):
        """Danh sách proxy: password KHÔNG ra khỏi backend; chọn theo id."""
        try:
            _pool.sync_usage(_store.accounts)
        except Exception:
            # Chỉ là số liệu usedBy. Ổ read-only / file bị khoá ⇒ KHÔNG được
            # làm hỏng đường đọc: trước đây cả hàm trả ok:False, items:[] và
            # UI mất sạch danh sách proxy chỉ vì không ghi được thống kê.
            pass
        try:
            items = _pool.describe()
        except Exception as e:
            return {**_err(e), "items": [], "count": 0}
        return {"ok": True, "items": items, "count": len(items),
                "alive": sum(1 for i in items if i.get("alive") is True),
                "dead": sum(1 for i in items if i.get("alive") is False),
                "untested": sum(1 for i in items if i.get("alive") is None)}

    def add_proxies(self, text):
        try:
            if not isinstance(text, str):
                return {"ok": False, "error": "danh sách proxy phải là văn bản",
                        "added": 0, "skipped": 0, "bad": []}
            return {"ok": True, **_pool.add_many(text)}
        except Exception as e:
            return {**_err(e), "added": 0, "skipped": 0, "bad": []}

    def remove_proxy(self, pid):
        try:
            return _pool.remove(pid)
        except Exception as e:
            # _pool.remove gọi save() -> PermissionError khi file bị khoá; ném
            # ra khỏi Api thì JS chỉ thấy promise reject, không có câu tiếng Việt
            return {**_err(e), "ok": False}

    def test_proxies(self, ids=None):
        try:
            # JS có thể gửi 1 id dạng CHUỖI ⇒ `i["id"] in "px_ab"` khớp
            # theo KÝ TỰ ⇒ test nhầm 2 proxy thay vì 1. Ép về list.
            if isinstance(ids, str):
                ids = [ids]
            r = _pool.test_all(only_ids=ids or None)
            try:
                _pool.sync_usage(_store.accounts)
            except Exception:
                pass          # chỉ là thống kê usedBy — xem proxies()
            return r
        except Exception as e:
            return {**_err(e), "items": _pool.describe()}

    def assign_proxy(self, acc_id, proxy_url="", auto=False, proxy_id=""):
        try:
            return self._assign_proxy(acc_id, proxy_url, auto, proxy_id)
        except Exception as e:
            # _write_json ném PermissionError khi data/ read-only / file bị khoá.
            # Không bọc thì nó thoát ra JS: nút "Gán proxy" chết im lặng.
            return _err(e)

    def _assign_proxy(self, acc_id, proxy_url="", auto=False, proxy_id=""):
        """Gán proxy; UI gửi proxy_id, URL thật không rời backend."""
        acc = _account(acc_id)
        if not acc:
            return {"ok": False, "error": "không thấy tài khoản"}
        if proxy_id and not auto:
            item = _pool.get(str(proxy_id).strip())
            if not item:
                return {"ok": False, "error": "proxy trong kho không tồn tại"}
            proxy_url = item["url"]
        # "" = XOÁ proxy. Không có nhánh này thì user đã lỡ ghi proxy rác
        # ("khong-phai-proxy") chỉ còn đường save_account(clear_proxy=True),
        # và mọi lần "Làm mới" trả ok=False mãi mãi.
        if not auto and not str(proxy_url or "").strip():
            acc["proxy"] = ""
            _store.upsert_account(acc)
            with _sess_lock:
                for k in [k for k in list(_sessions) if k.startswith(str(acc_id) + "|")]:
                    _sessions.pop(k, None)
            return self._public_account_result(acc_id)
        if auto:
            used = [_acc_proxy(a) for a in _store.accounts
                    if a.get("id") != acc_id and _acc_proxy(a)]
            mine = _acc_proxy(acc)
            cands = [dict(i, url=_pool.get(i["id"]).get("url", ""))
                     for i in _pool.describe()]
            cands = [i for i in cands if i["url"] not in used]
            if not cands:
                return {"ok": False, "error": "pool không còn proxy chưa dùng"}
            # giữ proxy hiện tại nếu nó vẫn tốt nhất
            pick = min(cands, key=lambda i: (
                i.get("alive") is not True,          # sống trước
                len(i.get("usedBy") or []),          # ít dùng
                -(i.get("checkedAt") or 0),           # mới test
            ))
            if mine and mine == pick["url"]:
                return self._public_account_result(acc_id, unchanged=True)
            proxy_url = pick["url"]
        if not proxy_url:
            return {"ok": False, "error": "proxy trống: dùng nút Sửa để chọn IP máy"}
        if not (auto or proxy_id):
            # URL do user/JS gửi: validate TRƯỚC khi ghi. proxy lấy từ kho đã
            # qua parse_proxy_line lúc add_many nên không cần kiểm lại.
            clean = _norm_proxy(proxy_url)
            if not clean:
                return {"ok": False,
                        "error": f"proxy không hợp lệ: '{str(proxy_url)[:60]}' "
                                 "(cần host:port, cổng 1-65535, scheme http/https/socks5)"}
            proxy_url = clean
        acc["proxy"] = str(proxy_url).strip()
        _store.upsert_account(acc)
        try:
            _pool.sync_usage(_store.accounts)
        except Exception:
            pass          # chỉ là thống kê usedBy — xem proxies()
        with _sess_lock:
            dead = [k for k in list(_sessions) if k.startswith(str(acc_id) + "|")]
            for k in dead:
                _sessions.pop(k, None)
        return self._public_account_result(acc_id)

    @staticmethod
    def _public_account_result(acc_id, unchanged=False):
        a = Api._public_account(_account(acc_id))
        return {"ok": True, "proxy": a["proxy"],
                "proxyMasked": a.get("proxyMasked", ""),
                "proxyId": a["proxy"], "unchanged": unchanged}

    def assign_proxies_bulk(self, acc_ids, auto=True, only_alive=True):
        """Cấp proxy tự động cho NHIỀU tài khoản, mỗi cái 1 proxy KHÁC NHAU.

        only_alive=True (mặc định): chỉ dùng proxy đã test và còn sống.
        Không đủ proxy sống -> báo thiếu, KHÔNG cấp proxy chết.
        """
        # acc_ids do JS gửi: 1.5 / True / "x" → "not iterable" trước mọi guard
        if not isinstance(acc_ids, (list, tuple)):
            msg = "danh sách tài khoản không hợp lệ"
            return {"ok": False, "assigned": [], "count": 0, "missing": 0,
                    "error": msg, "errors": [{"error": msg}]}
        ids = list(acc_ids)
        done, errs = [], []
        pool_all = [dict(i, url=_pool.get(i["id"]).get("url", ""))
                    for i in _pool.describe()]
        alive = [i for i in pool_all if i.get("alive") is True]
        if only_alive and not alive:
            return {"ok": False, "assigned": [],
                    "errors": [{"error": "chưa có proxy nào sống — bấm Kiểm tra tất cả trước"}],
                    "count": 0, "missing": len(ids)}

        # proxy đang bị tài khoản KHÁC (ngoài danh sách này) dùng
        outside = {_acc_proxy(a) for a in _store.accounts
                   if a.get("id") not in ids and _acc_proxy(a)}
        cands = [i for i in (alive if only_alive else pool_all)
                 if i["url"] not in outside and i["url"]]
        # ưu tiên proxy chưa ai dùng, rồi mới tới ít dùng
        cands.sort(key=lambda i: (len(i.get("usedBy") or []), -(i.get("checkedAt") or 0)))

        for n, aid in enumerate(ids):
            if n >= len(cands):
                errs.append({"id": aid, "error": "hết proxy phù hợp trong kho"})
                continue
            pick = cands[n]
            r = self.assign_proxy(aid, proxy_id=pick["id"])
            if r.get("ok"):
                done.append({"id": aid, "proxy": r.get("proxyMasked", ""),
                             "proxyMasked": r.get("proxyMasked", ""),
                             "proxyId": r.get("proxyId", "")})
            else:
                errs.append({"id": aid, "error": r.get("error") or r.get("msg")})
        return {"ok": bool(done), "assigned": done, "errors": errs,
                "count": len(done), "missing": len(errs)}

    # ---------------- kiểm tra thông tin tài khoản
    def account_check(self, acc_id):
        """Tài khoản có đủ thông tin để thi chưa (theo `required` của cuộc thi)."""
        acc = _account(acc_id)
        if not acc:
            return {"ok": False, "error": "không thấy tài khoản"}
        k = acc.get("contest")
        # accounts.json sửa tay ⇒ "contest": [] ⇒ `k not in REGISTRY` ném
        # TypeError (unhashable) ra khỏi Api ⇒ JS thấy promise reject câm.
        if not isinstance(k, str) or k not in REGISTRY:
            return {"ok": False, "error": "cuộc thi không hợp lệ"}
        c = get_contest(k, _session(acc_id), acc)
        # KHÔNG dùng `**` trực tiếp: check_account() cũng trả key "ok" nên nó
        # GHI ĐÈ "ok": True thành False khi thiếu trường → client không phân
        # biệt được "thiếu thông tin" với "lỗi server".
        res = c.check_account(acc)
        return {"ok": True, "complete": bool(res.get("ok")),
                "missing": res.get("missing", []),
                "missing_labels": res.get("missing_labels", []),
                "contest": k}

    # ---------------- form tài khoản cần gì
    def contest_form(self, key):
        """Trường cần điền khi thêm tài khoản cho cuộc thi `key`.

        Trả kèm `rounds` (kỳ dò được, có cache) để select kỳ có lựa chọn thật
        thay vì slug hard-code trong JS.
        """
        if not isinstance(key, str) or key not in REGISTRY:
            return {"ok": False, "error": "cuộc thi không hợp lệ"}
        cls = REGISTRY[key]
        c = cls(Session(""), {})
        d = c.describe()
        ok = True
        rounds = _rounds_cache.get(key)
        rounds = [r for r in rounds or [] if isinstance(r, dict)]
        # KHÔNG cache kết quả RỖNG: nếu lần dò lỗi mạng rồi cache [], thì
        # sau khi bấm "Làm mới" vẫn nhận [] → select "Kỳ thi" rỗng → không
        # lưu được tài khoản ATGT cho tới khi khởi động lại app
        if not rounds:
            try:
                # mọi tài khoản, không chỉ cái đầu — tài khoản 1 sai mật khẩu
                # không được làm select "Kỳ thi" rỗng (xem _candidates)
                # `until`: trước đây không có hạn ⇒ 1 account tar-pit = 90s,
                # N account = N×90s (đo được 180.19s với 2 account). Session
                # tự cắt timeout từng request theo hạn còn lại.
                import time as _t
                disc = _first_ok(key, lambda cc: cc.discover(),
                                 until=_t.monotonic() + 25.0)
                rounds = [r for r in (disc.get("rounds") or []) if isinstance(r, dict)]
                if rounds:
                    _rounds_cache[key] = rounds
                if disc.get("current"):
                    d["current"] = disc["current"]
                d["discover_detail"] = disc.get("detail", "")
                # envelope trung thuc: khong co kỳ thi + khong doc được -> ok=false.
                # `noop` = cuộc thi tự thêm (khong co adapter) -> van ok=true.
                ok = bool(rounds) or bool(disc.get("ok")) or bool(disc.get("noop"))
            except Exception as e:
                rounds = []
                ok = False
                d["discover_detail"] = "không dò được: " + _user_msg(e)[:110]
        d["rounds"] = rounds
        if "current" not in d:
            run = next((r for r in rounds if r.get("running")), None)
            d["current"] = (run or (rounds[-1] if rounds else {})).get("value", "")
        return {"ok": ok, **d}

    # ---------------- đăng nhập
    def login(self, acc_id):
        acc = _account(acc_id)
        if not acc:
            return {"ok": False, "msg": "không thấy tài khoản",
                    "error": "không thấy tài khoản"}
        import time as _t
        s = _session(acc_id)
        s.deadline = _t.monotonic() + 25.0
        try:
            c = get_contest(acc["contest"], s, acc)
            r = c.login()
            # QDND: login ghi memberId vào acc → lưu lại
            if r.get("ok") and acc.get("memberId"):
                _store.upsert_account(acc)
            # đăng nhập tay thành công mà không xoá cache ⇒ card vẫn đỏ tới 300s
            # (save_account đã clear; login/open_attempt thì chưa)
            _status_cache.clear()
            _rounds_cache.pop(acc.get("contest") or "", None)
            return r
        except Exception as e:
            return _err(e)
        finally:
            s.deadline = 0.0

    # ---------------- mở đề
    def open_attempt(self, acc_id):
        acc = _account(acc_id)
        if not acc:
            return {"ok": False, "msg": "không thấy tài khoản",
                    "error": "không thấy tài khoản"}
        import time as _t
        s = _session(acc_id)
        # ngân sách 25s: trước đây chuỗi _logged_in→login→/auth/me→/contest
        # = 4×30s không hạn tổng ⇒ user bấm "Bắt đầu làm bài" phải đợi 90s
        # trong khi đồng hồ thi đã chạy.
        # 60s: câu hỏi BHTG giờ tải SONG SONG (core/contests.py::_fetch_questions)
        # ⇒ 20 câu xong trong ~1 request chậm nhất, không phải 19 request tuần tự.
        # Hạn 25s cắt đúng giữa lúc tải ⇒ đề cụt 4/20 câu, app từ chối nộp.
        s.deadline = _t.monotonic() + 60.0
        try:
            c = get_contest(acc["contest"], s, acc)
            r = c.open_attempt()
            if r.get("ok") and acc.get("memberId"):
                _store.upsert_account(acc)
            _status_cache.clear()      # mở đề xong card phải cập nhật "còn N lượt"
            return r
        except Exception as e:
            return _err(e, full=True)
        finally:
            s.deadline = 0.0

    # ---------------- nộp bài
    def submit(self, acc_id, attempt, answers, sources=None, suggested=None):
        acc = _account(acc_id)
        if not acc:
            return {"ok": False, "msg": "không thấy tài khoản",
                    "error": "không thấy tài khoản"}
        import time as _t
        s = _session(acc_id)
        # Hạn cho cả lần nộp: trước đây mỗi PUT 30s, đề 20 câu ⇒ 600s với
        # đồng hồ thi đang chạy. Hạn phải > happy path (BHTG 20/20 = 61.0s)
        # ⇒ max(120, 8s/câu). Số câu lấy từ attempt (server trả questionCount).
        _qs = (attempt or {}).get("questions") if isinstance(attempt, dict) else None
        _n = len(_qs) if isinstance(_qs, list) else 0
        s.deadline = _t.monotonic() + max(120.0, _n * 8.0)
        try:
            c = get_contest(acc["contest"], s, acc)
            r = c.submit(attempt or {}, answers or {})
            if r.get("ok"):
                _save_submitted(acc, attempt, answers, r)
            # học đáp án đã dùng để lần sau khỏi tốn AI
            if r.get("ok"):
                try:
                    from core import auto
                    qs = (attempt or {}).get("questions") or (attempt or {}).get("multipleChoice") or []
                    qs = [q for q in qs if isinstance(q, dict)]
                    # id phải khớp với key mà JS dùng: BHTG dùng `index`,
                    # QDND dùng `thutu`, ATGT dùng `id`. Trước đây thiếu
                    # `index` → id = "None" cho MỌI câu → kho đáp án không
                    # học được cho BHTG/ATGT.
                    qn = [{"id": str(q.get("id") if q.get("id") is not None
                                     else (q.get("index") if q.get("index") is not None
                                           else q.get("thutu"))),
                           "text": q.get("text") or q.get("title") or q.get("content") or "",
                           "options": [{"key": o.get("key") or (chr(65 + i) if i < 26 else str(i)),
                                        "text": o.get("text") or ""}
                                       for i, o in enumerate(q.get("options") or [])
                                       if isinstance(o, dict)]}
                          for q in qs]
                    # answers của ATGT là dict {qid: {optionId, text}} → lấy text
                    _ans = (answers or {}).get("answers") if isinstance(answers, dict) else None
                    if not isinstance(_ans, dict):
                        _ans = answers if isinstance(answers, dict) else {}
                    _flat = {}
                    for k, v in _ans.items():
                        if isinstance(v, dict):
                            _flat[k] = v.get("text") or ""
                        else:
                            _flat[k] = v
                    # CHỈ HỌC vào kho câu có nguồn CHẮC CHẮN (html/bank).
                    # Đáp án do AI đoán có thể sai; học vào là đoán mù, lần sau
                    # app tô sai và gắn nhãn "đã học" ⇒ người dùng tin.
                    _src = sources or {}
                    # `suggested` = đáp án app ĐỀ XUẤT. Chỉ học câu user nộp
                    # ĐÚNG đề xuất — nếu user sửa tay thì lựa chọn đó có thể sai,
                    # học vào kho là đầu độc kho bằng nhãn "chắc chắn".
                    _sug = {str(k): (v.get("key") if isinstance(v, dict) else v)
                            for k, v in (suggested or {}).items()}
                    # đáp án user nộp dạng chữ cái (QĐND/BHTG) hay text (ATGT)
                    learned = auto.learn(qn, _flat, acc["contest"], _src,
                                         expected_keys=_sug or None)
                    # Bỏ qua = nguồn không chắc chắn (AI đoán) HOẶC user sửa tay
                    # khác đề xuất. Đếm trên đúng danh sách câu, không tính essay.
                    _qids = {q["id"] for q in qn}
                    _skipped = sum(1 for k in _qids
                                   if _src.get(str(k)) not in ("html", "bank"))
                    r["learned"] = learned
                    if _skipped:
                        r["learn_skipped"] = _skipped
                except Exception as _le:
                    # trước đây `pass` nuốt sạch: kho đáp án ngừng học mà không ai
                    # biết vì sao lần sau vẫn phải nhờ AI. Ghi lại để thấy được.
                    r["learn_error"] = f"{type(_le).__name__}: {_le}"[:160]
            return r
        except Exception as e:
            return _err(e, full=True)
        finally:
            s.deadline = 0.0

    # ---------------- tự động trả lời trắc nghiệm
    def auto_solve(self, contest_key, questions, use_ai=True):
        """Tự điền câu trắc nghiệm. KHÔNG đụng phần tự luận."""
        try:
            from core import auto
            cfg = _store.cfg
            qs = []
            # JS gửi sai kiểu: item là str, hoặc `questions` cả là bool/số ⇒
            # `.get()` ném AttributeError / TypeError. Chỉ giữ item dict.
            questions = [q for q in (questions if isinstance(questions, (list, tuple)) else [])
                         if isinstance(q, dict)]
            # `contest_key` là list/dict ⇒ `contest_key in REGISTRY` ném TypeError
            # (unhashable) ⇒ "Lỗi khi xử lý: TypeError". Ép chuỗi ở cửa.
            contest_key = contest_key if isinstance(contest_key, str) else str(contest_key or "")
            for q in questions:
                qs.append({"id": str(q.get("id") if q.get("id") is not None else q.get("thutu")),
                           "text": q.get("text") or q.get("title") or "",
                           "options": q.get("options") or [],
                           "correctKey": q.get("correctKey") or "",
                           "media": bool(q.get("media"))})
            name = REGISTRY[contest_key].name if contest_key in REGISTRY else contest_key
            r = auto.solve(contest_key, name, qs, cfg, use_ai=bool(use_ai))
            r["ok"] = True
            r["bank"] = auto.bank_size()
            return r
        except Exception as e:
            return {**_err(e), "answers": {}, "sources": {},
                    "stats": {"total": 0, "solved": 0, "html": 0, "bank": 0, "ai": 0, "unsolved": 0}}

    def answers_bank(self):
        from core import auto
        try:
            return {"ok": True, "count": auto.bank_size()}
        except Exception as e:
            return {**_err(e), "count": 0}

    # ---------------- AI cho phần tự luận
    def ai_models(self):
        return ai_models(_store.cfg)

    def ai_write(self, prompt, system=""):
        # prompt/system do JS gửi: 1.5 / True / list → AttributeError .strip()
        if not isinstance(prompt, str) or not prompt.strip():
            return {"ok": False, "text": "ERR prompt rỗng hoặc không hợp lệ"}
        if not isinstance(system, str):
            system = ""
        txt = ai_complete(prompt, system, _store.cfg)
        return {"ok": not txt.startswith("ERR"), "text": txt}

    # ---------------- tiện ích
    def open_verify(self, acc_id, url):
        """Mở trang challenge trong cửa sổ nhỏ; không điều hướng cả app."""
        acc = _account(acc_id)
        if not acc or acc.get("contest") != "bhtg":
            return {"ok": False, "error": "chỉ hỗ trợ xác minh BHTG"}
        u = str(url or "").strip()
        try:
            from urllib.parse import urlparse
            p = urlparse(u)
            if p.scheme != "https" or p.hostname != "cuocthi.div.gov.vn":
                return {"ok": False, "error": "địa chỉ xác minh BHTG không hợp lệ"}
            import webview
            win = _verify_windows.get(acc_id)
            if not win:
                win = webview.create_window("Xác minh CAPTCHA — BHTG", u,
                                            width=640, height=420, resizable=True,
                                            on_top=True, focus=True)
                _verify_windows[acc_id] = win
                _win_ref.append(win)
            else:
                win.load_url(u)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def finish_verify(self, acc_id):
        """Nhận cookie tạm trong RAM, kiểm tra login; không lưu cookie ra đĩa."""
        win = _verify_windows.get(str(acc_id or ""))
        acc = _account(acc_id)
        if not win or not acc or acc.get("contest") != "bhtg":
            return {"ok": False, "error": "chưa mở cửa sổ xác minh BHTG"}
        try:
            session = _session(acc_id)
            n = _copy_verify_cookies(win, session, "cuocthi.div.gov.vn")
            _verify_windows.pop(acc_id, None)
            try:
                win.destroy()
            except Exception:
                pass
            _status_cache.clear()
            _rounds_cache.pop("bhtg", None)
            return {"ok": True, "msg": "Đã nhận xác minh. App đang tiếp tục thao tác."}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def open_site(self, url):
        """Mở trang cuộc thi đã biết ở cửa sổ riêng."""
        u = str(url or "").strip()
        try:
            from urllib.parse import urlparse
            p = urlparse(u)
            if p.scheme not in ("http", "https") or not p.netloc:
                return {"ok": False, "error": "địa chỉ không hợp lệ"}
            from core.contests import REGISTRY
            allowed = {_url_host(c.origin) for c in REGISTRY.values()} - {""}
            if _url_host(u) not in allowed:
                return {"ok": False, "error": "chỉ mở được trang của cuộc thi trong danh sách"}
        except Exception as e:
            return {"ok": False, "error": str(e)}
        try:
            import webview
            _win_ref.append(webview.create_window(
                "Xác minh — " + p.netloc, u, width=1100, height=840))
            return {"ok": True, "url": u}
        except Exception as e:
            try:
                import webbrowser
                webbrowser.open(u)
                return {"ok": True, "url": u, "external": True}
            except Exception:
                return {"ok": False, "error": str(e)}

    def open_external(self, url):
        try:
            import webbrowser
            webbrowser.open(url)
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def data_dir(self):
        # đọc store.DATA_DIR tại LÚC DÙNG: biến import ở đầu file đóng băng lúc
        # import, nên test/probe đổi DATA_DIR thì UI vẫn báo đường dẫn cũ.
        from core import store as _st
        return str(_st.DATA_DIR)


_mutex = None            # handle named mutex — tạo 1 lần cho mỗi process
_WIN_TITLE = "ContestHub — Tổng hợp cuộc thi"


def _url_host(u: str) -> str:
    """Host (lowercase) của URL — rỗng nếu không parse được."""
    try:
        from urllib.parse import urlparse
        return (urlparse(str(u or "")).hostname or "").lower()
    except Exception:
        return ""


def _copy_verify_cookies(win, session, host: str) -> int:
    """Chuyển cookie từ WebView sau khi user tự xác minh; không lưu ra đĩa/log."""
    import email.utils
    from http.cookiejar import Cookie
    from urllib.parse import urlparse

    current = win.get_current_url() or ""
    if urlparse(current).hostname != host:
        raise ValueError("cửa sổ xác minh đã chuyển sang host khác")
    copied = 0
    for jar in win.get_cookies() or []:
        for name, morsel in jar.items():
            domain = (morsel["domain"] or host).lower()
            if domain.startswith("."):
                domain = domain[1:]
            if domain != host or not name:
                continue
            raw_exp = morsel["expires"]
            expires = None
            if raw_exp:
                dt = email.utils.parsedate_to_datetime(raw_exp)
                expires = int(dt.timestamp())
                if expires <= __import__("time").time():
                    continue
            cookie = Cookie(
                version=0, name=name, value=morsel.value, port=None,
                port_specified=False, domain=host, domain_specified=True,
                domain_initial_dot=False, path=morsel["path"] or "/",
                path_specified=True, secure=bool(morsel["secure"]),
                expires=expires, discard=expires is None, comment=None,
                comment_url=None, rest={"HttpOnly": None} if morsel["httponly"] else {},
                rfc2109=False)
            session.jar.set_cookie(cookie)
            copied += 1
    if not copied:
        raise ValueError("chưa lấy được cookie xác minh; giải xong rồi thử lại")
    return copied


# Giữ tham chiếu cửa sổ con: pywebview gắn window vào guilib, nhưng không giữ
# list riêng ⇒ GC có thể thu handle trong lúc cửa sổ còn mở.
_win_ref: list = []
_verify_windows: dict[str, Any] = {}


def _instance_taken() -> bool:
    """True nếu ĐÃ có instance ContestHub khác đang chạy.

    Vì sao không chỉ dùng cổng 19924: có khe TOCTOU. A `bind()` OK → B `bind()`
    ném → B `FindWindowW` trả 0 vì A CHƯA kịp `create_window` → B rơi vào nhánh
    "không phải app mình, cứ chạy tiếp" ⇒ 2 cửa sổ, 2 process cùng ghi
    `data/accounts.json` (đo được với 2 lần bấm cách nhau 150ms). Named mutex
    do OS cấp là nguyên tử, không có khe đó.

    Không phải Windows / ctypes lỗi ⇒ False, để guard cổng 19924 lo như cũ.
    """
    global _mutex
    if _mutex:
        return False                       # đã tạo trong chính process này
    try:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.CreateMutexW(None, False, "Global\\ContestHubSingleInstance")
    except Exception:
        return False
    if not h:
        return False
    if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
        try:
            k32.CloseHandle(h)
        except Exception:
            pass
        return True
    _mutex = h                              # giữ tới khi process chết
    return False


def _foreground_existing() -> bool:
    """Đưa cửa sổ instance cũ lên trước. False nếu không tìm thấy."""
    try:
        import ctypes
        hwnd = ctypes.windll.user32.FindWindowW(None, _WIN_TITLE)
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 9)      # SW_RESTORE
            ctypes.windll.user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def main():
    global _window, _lock_sock
    _log(f"Khoi dong ContestHub | base={BASE} | frozen={getattr(_sys, 'frozen', False)}")
    if _instance_taken():
        # instance khác đang chạy: đưa nó lên trước rồi thoát. Không tìm thấy
        # cửa sổ (nó còn đang boot) thì vẫn thoát — 2 instance cùng ghi data/
        # tệ hơn nhiều so với việc người dùng bấm lại sau 1 giây.
        _foreground_existing()
        return
    # chỉ cho 1 instance: cổng OS giữ tới khi tiến trình chết, kể cả bị kill cứng
    import socket
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", 19924))
        lock.listen(1)
        # giữ tham chiếu: socket chỉ còn được GC giữ, đường thoát sớm (thiếu ui/)
        # sẽ nhả cổng và guard 1-instance mất tác dụng.
        _lock_sock = lock
    except OSError:
        # bind ném ⇒ socket chưa bao giờ giữ cổng, nhưng fd vẫn mở. Đóng ngay:
        # cả hai nhánh dưới đều không dùng lại nó (một return, một chạy tiếp).
        try:
            lock.close()
        except OSError:
            pass
        # Cổng bận. Có thể là instance cũ của app (đưa lên trước) HOẶC app KHÁC
        # đang giữ cổng 19924 — trước đây trường hợp sau thì return luôn, bấm
        # đúp thấy "không có gì xảy ra". Chỉ thoát khi thật sự tìm thấy cửa sổ cũ.
        if _foreground_existing():
            return
        # không phải app mình → cứ chạy tiếp (lock chỉ là tiện ích, không bắt buộc)

    # dùng RES_DIR: khi đóng gói .exe, ui/ nằm trong _MEIPASS chứ không cạnh .exe
    ui = RES_DIR / "ui" / "index.html"
    if not ui.is_file():
        # build thiếu ui/ (hoặc _MEIPASS không có): trước đây pywebview ném
        # trong create_window, bản --windowed không console ⇒ không ai biết vì sao.
        _log(f"THIEU UI: {ui}")
        try:
            _lock_sock and _lock_sock.close()      # thoát thật thì nhả cổng
        except OSError:
            pass
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, f"Thiếu giao diện:\n{ui}\n\nCài lại ứng dụng.", "ContestHub", 0x10)
        except Exception:
            pass
        return
    _window = webview.create_window(
        "ContestHub — Tổng hợp cuộc thi",
        str(ui),
        js_api=Api(),
        width=1240, height=820, min_size=(980, 660),
        background_color="#0B0F14",
    )
    webview.start(debug=False)


if __name__ == "__main__":
    main()
