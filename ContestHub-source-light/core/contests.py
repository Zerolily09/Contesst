"""
ContestHub — adapter từng cuộc thi.
Mỗi adapter: login() · open_attempt() · submit() · describe()
Chỉ dùng HTTP thuần (urllib) để không phụ thuộc trình duyệt.
"""
from __future__ import annotations

import json
import re
from typing import Any

from .store import Session


class BaseContest:
    key = ""
    name = ""
    origin = ""
    has_account = True          # BHTG/QDND: có mật khẩu; ATGT: chỉ SĐT+CCCD
    has_essay = False
    notes = ""

    # ---------- form đăng nhập mà UI cần vẽ
    login_fields: list[dict[str, str]] = []

    # trường BẮT BUỘC để thi được (UI đánh dấu *, chặn lưu nếu thiếu)
    required: list[str] = []

    # trường do hệ thống tự điền khi bấm "Làm mới" (kỳ/tuần đang chạy)
    auto_fields: list[str] = []

    # True = adapter tự viết, đầy đủ chức năng (đăng nhập/lấy đề/nộp).
    # False = mục "chỉ theo dõi" — chỉ hiện hạn + link mở trang thi.
    full = True

    # lưu vào data/contests.json để khôi phục sau khi khởi động lại
    persist = False

    def __init__(self, session: Session, account: dict[str, Any]):
        self.s = session
        self.acc = account or {}
        # Cache dò-một-lần (token QĐND, action id ATGT) phải là của RIÊNG instance.
        # Để ở class attr thì 2 tài khoản chạy song song dùng chung token phiên →
        # POST của tài khoản này mang token của tài khoản kia ⇒ server trả 500.
        self._tok_cache = ""
        self._act_cache = ""

    def login(self) -> dict[str, Any]:
        return {"ok": True, "msg": "không cần đăng nhập"}

    def open_attempt(self) -> dict[str, Any]:
        raise NotImplementedError

    def submit(self, attempt: dict[str, Any], answers: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        """Hạn chót + trạng thái. Adapter nào không lấy được thì trả unknown."""
        return {"ok": False, "state": "unknown", "deadline": "", "detail": ""}

    def discover(self) -> dict[str, Any]:
        """Dò kỳ/tuần đang chạy để tự điền vào tài khoản.

        Trả {ok, rounds: [{value,label,deadline,deadline_text,state,running}],
             current: value, filled: {field: value}, detail}
        Mặc định: không có gì để dò (cuộc thi dùng chung 1 kỳ).
        """
        # `noop` = "không đọc trang nào, đừng tính là làm mới thành công".
        # Thiếu cờ này thì cuộc thi tự thêm (AddedContest, không adapter) làm
        # `refresh_contests` đếm ok_n ≥ 1 ⇒ toast xanh "Đã làm mới 1 cuộc thi"
        # trong khi mọi adapter thật đều chết. Giữ `ok: True` để đường
        # contest_form/#rounds không đổi hành vi.
        return {"ok": True, "rounds": [], "current": "", "filled": {},
                "detail": "", "noop": True}

    def describe(self) -> dict[str, Any]:
        return {"key": self.key, "name": self.name, "origin": self.origin,
                "has_account": self.has_account, "has_essay": self.has_essay,
                "notes": self.notes, "login_fields": self.login_fields,
                "required": self.required, "auto_fields": self.auto_fields,
                "full": self.full}

    # ---------- kiểm tra tài khoản có đủ thông tin để thi
    def check_account(self, acc: dict[str, Any] | None = None) -> dict[str, Any]:
        a = acc if acc is not None else self.acc
        miss = [f for f in self.required if not str(a.get(f) or "").strip()]
        labels = {f["name"]: f["label"] for f in self.login_fields}
        # Khoá có trong `required` nhưng KHÔNG có ô nhập nào trong form (máy tự
        # điền). Thiếu nhãn ⇒ toast hiện chuỗi thô "round", user không biết sửa ở đâu.
        # ponytail: chỉ 2 khoá hiện có; thêm site mới thì thêm nhãn ở đây.
        labels.setdefault("round", "Kỳ thi")
        labels.setdefault("weekNo", "Tuần thi")
        return {"ok": not miss, "missing": miss,
                "missing_labels": [labels.get(m, m) for m in miss]}


# ---------------------------------------------------------------- hạn chót
def _http_msg(code: int) -> str:
    """Dịch mã HTTP sang câu người dùng hiểu được."""
    if code == 0:
        # Session trả 0 cho timeout / DNS / từ chối kết nối / proxy chết.
        # "trang thi trả mã 0" khiến user tưởng lỗi trang trong khi chỉ mất mạng.
        return "không kết nối được tới trang thi (mạng/proxy/timeout)"
    if code == 401:
        # 401 = KHÔNG có phiên hợp lệ, không phải sai mật khẩu. Server BHTG trả
        # kèm body {"message":"Phiên đăng nhập đã hết hạn..."} — đổ lỗi cho mật
        # khẩu khiến user đi đổi mật khẩu vô ích.
        return "phiên đăng nhập đã hết hạn — đăng nhập lại"
    if code == 403:
        return "trang thi từ chối quyền truy cập (403) — tài khoản không được phép"
    if code == 404:
        return "không tìm thấy trang bài thi — trang đổi đường dẫn hoặc kỳ đã đóng"
    if code == 429:
        return "trang thi đang giới hạn truy cập — chờ vài phút rồi thử lại"
    if 500 <= code < 600:
        return f"máy chủ trang thi đang lỗi ({code}) — thử lại sau"
    if 400 <= code < 500:
        return f"trang thi từ chối yêu cầu ({code})"
    return f"trang thi trả mã {code}"


def _not_json(body: str) -> str:
    """Câu giải thích khi server trả KHÔNG phải JSON.

    Thường gặp nhất là phiên đăng nhập hết hạn: server redirect về trang login
    và trả HTML với HTTP 200. Nói "JSON lỗi" thì user tưởng app hỏng.
    """
    low = (body or "")[:500].lower()
    if "<html" in low or "<!doctype" in low or "đăng nhập" in low or "login" in low:
        return "phiên đăng nhập đã hết — server trả trang đăng nhập thay vì dữ liệu, đăng nhập lại"
    return "server trả dữ liệu không phải JSON"


def _srv_msg(code: int, body: str) -> str:
    """Câu lỗi ưu tiên `message` server gửi — server nói đúng lý do hơn câu tự dịch.

    BHTG trả 401 kèm `{"message":"Phiên đăng nhập đã hết hạn. Vui lòng đăng nhập
    lại."}`; vứt body đi rồi tự đoán là bỏ thông tin đúng duy nhất có được.
    """
    # Session tự trả body "ERR …" khi hết ngân sách 25s (status/deadline) hoặc
    # proxy hỏng. `_http_msg(0)` biến nó thành "không kết nối được tới trang thi
    # (mạng/proxy/timeout)" ⇒ user tưởng mất mạng và bấm lại liên tục, trong khi
    # lý do thật là app tự bỏ cuộc vì trang quá tải.
    b = str(body or "").strip()
    if b.startswith("ERR "):
        b = b[4:].strip()
        if b.startswith("hết thời gian chờ trang thi") or b.startswith("cấu hình proxy"):
            return b[:200]                       # câu tiếng Việt do Session tự viết
        if "timed out" in b or "Timeout" in b:
            return "quá thời gian chờ trang thi — thử lại sau"
        # URLError / ConnectionReset / … ⇒ lỗi mạng thật, dịch chung
        return _http_msg(code)
    try:
        m = json.loads(b).get("message")
    except Exception:
        m = None
    if isinstance(m, str) and m.strip():
        return m.strip()[:200]
    return _http_msg(code)


# Dấu hiệu trang thi bắt XÁC MINH NGƯỜI THẬT (Cloudflare/Turnstile/reCAPTCHA).
# App chạy bằng HTTP thuần nên KHÔNG giải được — và không được thử. Việc đúng
# là mở trang thật trong app để người dùng tự bấm.
_VERIFY_HINTS = ("xác minh", "captcha", "turnstile", "recaptcha", "hcaptcha",
                 "cf-chl", "challenge-platform", "verify you are human",
                 "are you a human", "not a robot", "không phải máy")


def _is_verify_gate(code: int, body: str) -> bool:
    low = str(body or "")[:4000].lower()
    return any(h in low for h in _VERIFY_HINTS)


def _fail_msg(prefix: str, code: int, body: str, limit: int = 200) -> str:
    """Câu lỗi cho người dùng: dịch body server + mã HTTP.

    Mã 0 KHÔNG phải HTTP (mất mạng/proxy/timeout) ⇒ KHÔNG ghi "HTTP 0" (user
    tưởng lỗi trang thi). Body thô ("ERR TimeoutError: timed out") cũng không
    được lộ ra UI.
    """
    why = _srv_msg(code, body)[:limit]
    return f"{prefix} lỗi HTTP {code}: {why}" if code else f"{prefix} lỗi: {why}"


def _parse_dt(raw: str):
    """'2026-11-29T16:59:00.000Z' / '2026-11-29T16:59:00+07:00' → datetime UTC aware."""
    from datetime import datetime, timezone
    if not raw:
        return None
    txt = str(raw).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _state_of(deadline_raw: str, soon_hours: int = 72) -> str:
    """active (còn hạn) · soon (còn hạn nhưng <72h) · expired · unknown."""
    from datetime import datetime, timezone
    dt = _parse_dt(deadline_raw)
    if not dt:
        return "unknown"
    left = (dt - datetime.now(timezone.utc)).total_seconds()
    if left <= 0:
        return "expired"
    return "soon" if left <= soon_hours * 3600 else "active"


def vn_fmt(deadline_raw: str) -> str:
    """'2026-11-29T16:59:00Z' → '29/11/2026 23:59' (giờ VN)."""
    from datetime import timedelta
    dt = _parse_dt(deadline_raw)
    if not dt:
        return ""
    return (dt + timedelta(hours=7)).strftime("%d/%m/%Y %H:%M")



# ============================================================ BHTGVN
class BHTG(BaseContest):
    key = "bhtg"
    name = "Bảo hiểm tiền gửi Việt Nam 2026"
    origin = "https://cuocthi.div.gov.vn"
    has_account = True
    has_essay = False
    notes = "20 câu / 15 phút, 3 lượt mỗi tuần. Đề bốc ngẫu nhiên từ kho lớn."
    login_fields = [
        {"name": "phone", "label": "Số điện thoại", "type": "text"},
        {"name": "password", "label": "Mật khẩu", "type": "password"},
    ]
    required = ["phone", "password"]
    auto_fields = ["weekNo"]

    def _contest_info(self):
        """GET `/api/bff/contest`; 401 ⇒ login lại ĐÚNG MỘT lần rồi thử lại.

        `_logged_in()` có thể trả True mà `/contest` vẫn 401 (server huỷ phiên
        phía server) ⇒ retry phải bám vào mã HTTP của chính request này, không
        bám vào `_logged_in()`. Login lại cũng 401 thì thôi, không lặp.
        """
        c, _, body = self.s.get(self.origin + "/api/bff/contest")
        if c == 401 and self.login().get("ok"):
            c, _, body = self.s.get(self.origin + "/api/bff/contest")
        return c, body

    def discover(self):
        """BHTG chạy theo TUẦN. Chỉ biết tuần khi đã đăng nhập."""
        if not self._logged_in():
            r = self.login()
            if not r.get("ok"):
                return {"ok": False, "rounds": [], "current": "", "filled": {},
                        "detail": "không đăng nhập được: " + str(r.get("msg"))[:80]}
        c, body = self._contest_info()
        if c != 200:
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": _srv_msg(c, body)}
        try:
            d = json.loads(body)
        except Exception:
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": _not_json(body)}
        # server đổi shape (list/null/str) → .get() sẽ AttributeError, không được crash
        if not isinstance(d, dict):
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": "JSON lạ (không phải object)"}
        wk = d.get("currentWeek")
        wk = wk if isinstance(wk, dict) else {}
        # `endsAt` là epoch SỐ (server đổi shape) ⇒ để nguyên số ⇒ `deadline`
        # nhận int ⇒ app_web.refresh_contests sort `deadline or "9999"` ⇒ so số
        # với chuỗi ⇒ TypeError ⇒ CẢ lần làm mới chết, không chỉ 1 cuộc thi.
        # Ép chuỗi: số thành "1799999999" ⇒ _parse_dt không parse được ⇒
        # state="unknown", deadline_text="" — đúng nghĩa "không đọc được hạn".
        raw = str(wk.get("endsAt") or "")
        no = wk.get("weekNo")
        rounds = []
        if no:
            dl = vn_fmt(raw)
            rounds.append({"value": str(no),
                           "label": f"Tuần {no}" + (f" — hết {dl}" if dl else ""),
                           "deadline": raw, "deadline_text": dl,
                           "state": _state_of(raw),
                           "running": _state_of(raw) in ("active", "soon")})
        if no:
            detail = "tuần " + str(no)
        elif not raw:
            detail = "server chưa mở tuần mới"
        else:
            detail = "tuần chưa rõ"
        return {"ok": bool(no) or bool(raw), "rounds": rounds,
                "current": str(no) if no else "",
                "filled": {"weekNo": no} if no else {},
                "detail": detail}

    def login(self):
        phone = self.acc.get("phone") or ""
        pwd = self.acc.get("password") or ""
        if not phone or not pwd:
            return {"ok": False, "msg": "thiếu SĐT/mật khẩu"}
        code, _, body = self.s.post_json(self.origin + "/api/bff/auth/login",
                                         {"phone": phone, "password": pwd},
                                         referer=self.origin + "/login")
        if code not in (200, 201):
            if _is_verify_gate(code, body):
                # App KHÔNG giải được chốt xác minh (và không được thử). Trả cờ
                # để UI mở trang thật cho người dùng bấm tay.
                return {"ok": False, "need_verify": True,
                        "url": self.origin + "/",
                        "msg": "trang thi yêu cầu xác minh người thật — mở trang để tự xác minh"}
            return {"ok": False, "msg": _srv_msg(code, body)}
        # HTTP 200 KHÔNG đủ: sai mật khẩu → server redirect về trang login và
        # trả HTML 200 ⇒ app báo "đăng nhập OK" trong khi mọi POST sau là guest.
        # `isinstance(..., dict)` cũng KHÔNG đủ: server trả 200 kèm
        # `{"message":"Số điện thoại hoặc mật khẩu không đúng"}` ⇒ app tưởng đã
        # đăng nhập, mọi POST sau chạy như guest và user chỉ thấy "trang thi từ
        # chối" ở bước sau. Phải soi nội dung.
        try:
            d = json.loads(body)
        except Exception:
            if _is_verify_gate(code, body):
                return {"ok": False, "need_verify": True, "url": self.origin + "/",
                        "msg": "trang thi yêu cầu xác minh người thật — mở trang để tự xác minh"}
            return {"ok": False, "msg": "đăng nhập thất bại — " + _not_json(body)}
        if _is_verify_gate(code, body):
            return {"ok": False, "need_verify": True, "url": self.origin + "/",
                    "msg": "trang thi yêu cầu xác minh người thật — mở trang để tự xác minh"}
        if not isinstance(d, dict):
            return {"ok": False, "msg": "đăng nhập thất bại — server trả JSON lạ (không phải object)"}
        u = d.get("user")
        if isinstance(u, dict) and u:
            pass                        # body thật: có user
        elif not d or u is not None or d.get("error") or d.get("message"):
            # {"user":{}} · {} · {"error":...} · {"message":"sai mật khẩu"} ·
            # {"message":"ThrottlerException"} — đều là THẤT BẠI.
            why = d.get("message") or d.get("error") or "server không trả thông tin người dùng"
            return {"ok": False, "msg": "đăng nhập thất bại — " + str(why)[:160]}
        code2, _, me = self.s.get(self.origin + "/api/bff/auth/me")
        info = ""
        try:
            u = json.loads(me).get("user") or {}
            info = (u.get("profile") or {}).get("fullName") or u.get("phone") or ""
        except Exception:
            pass
        c, _, cont = self.s.get(self.origin + "/api/bff/contest")
        left = None
        try:
            left = json.loads(cont).get("attemptsLeft")
        except Exception:
            pass
        return {"ok": True, "msg": f"đăng nhập OK — {info}" + (f", còn {left} lượt" if left is not None else "")}

    def _logged_in(self) -> bool:
        """Server trả 200 cho guest ở /auth/me → phải soi nội dung, không chỉ status.

        Chỉ `code == 200` thì guest cũng "đã đăng nhập" ⇒ open_attempt/submit bỏ
        qua bước login rồi chết ở 401 với câu "trang thi từ chối đăng nhập".
        """
        code, _, body = self.s.get(self.origin + "/api/bff/auth/me")
        if code != 200:
            # Endpoint không tồn tại (site đổi) → không kết luận được; dùng lại
            # phép thử cũ thay vì coi như luôn hết phiên (mỗi lần mở đề lại login).
            # NHƯNG status 200 vẫn CHƯA đủ: guest cũng được 200 ⇒ phải soi body,
            # nếu không guest bị coi là đã đăng nhập và open_attempt chết ở 401.
            c2, _, b2 = self.s.get(self.origin + "/api/bff/contest")
            if c2 != 200:
                return False
            try:
                d = json.loads(b2)
            except Exception:
                return False
            return isinstance(d, dict) and bool(d)
        try:
            u = json.loads(body).get("user")
        except Exception:
            return False
        return isinstance(u, dict) and bool(u)

    def open_attempt(self):
        # đảm bảo đã đăng nhập (open_attempt gọi thẳng từ UI cũng phải login trước)
        if not self._logged_in():
            r = self.login()
            if not r.get("ok"):
                # giữ cờ need_verify để UI mở trang cho người dùng tự xác minh
                if r.get("need_verify"):
                    return {"ok": False, "need_verify": True, "url": r.get("url"),
                            "msg": r.get("msg")}
                return {"ok": False, "msg": "chưa đăng nhập: " + r.get("msg", "")}
        code, _, body = self.s.post_json(self.origin + "/api/bff/quiz/attempts", {},
                                         referer=self.origin + "/")
        if code == 401 and self.login().get("ok"):
            # 401 = request KHÔNG được xác thực ⇒ server chưa tạo đề, thử lại an
            # toàn (không tốn thêm lượt). Không retry thì user mở lại mù, có thể
            # đốt lượt thật.
            code, _, body = self.s.post_json(self.origin + "/api/bff/quiz/attempts", {},
                                             referer=self.origin + "/")
        if code not in (200, 201):
            if _is_verify_gate(code, body):
                return {"ok": False, "need_verify": True, "url": self.origin + "/",
                        "msg": "trang thi yêu cầu xác minh người thật — mở trang để tự xác minh"}
            return {"ok": False, "msg": _srv_msg(code, body)}
        try:
            d = json.loads(body or "")
        except Exception:
            if _is_verify_gate(code, body):
                return {"ok": False, "need_verify": True, "url": self.origin + "/",
                        "msg": "trang thi yêu cầu xác minh người thật — mở trang để tự xác minh"}
            return {"ok": False,
                    "msg": "server trả về không đọc được (HTML/rỗng thay vì JSON) — "
                           "chưa mở được đề. Kiểm tra lại phiên đăng nhập."}
        if not isinstance(d, dict):
            return {"ok": False, "msg": "server trả JSON lạ (không phải object) — chưa mở được đề"}
        aid, refs = d.get("attemptId"), d.get("questionRefs")
        # Hai shape: `question`+`questionRefs` (tải thêm từng câu) và server trả
        # sẵn `questions[]`. Chỉ nhận shape đầu = báo "hết lượt" cho đề có thật.
        pre = d.get("questions")
        pre = [q for q in pre if isinstance(q, dict)] if isinstance(pre, list) else []
        one = d.get("question")
        if not aid or not (pre or (isinstance(refs, list) and refs and isinstance(one, dict))):
            # thiếu attemptId/câu hỏi = server không mở đề (hết lượt / sai shape)
            return {"ok": False,
                    "msg": "server không mở đề (thiếu attemptId/questionRefs) — "
                           "có thể đã hết lượt tuần này."}
        qs = pre or [one]
        total = len(qs) if pre else len(refs)
        lost = 0
        note = ""
        if not pre:
            got, errs = self._fetch_questions(aid, list(refs[1:]))
            qs.extend(got)
            lost = (len(refs) - 1) - len(got)
            note = errs[0] if errs else ""
        # `missing` > 0 = đề server đã tạo nhưng tải hụt câu. KHÔNG chặn ở đây (lượt
        # đã bị trừ, chặn chỉ khiến user mở lại và mất thêm lượt) — nhưng `submit()`
        # TỪ CHỐI nộp đề thiếu câu, vì nộp là mất điểm chắc chắn.
        return {"ok": True, "attemptId": aid, "deadlineAt": d.get("deadlineAt"),
                "questionCount": total, "missing": lost, "missingNote": note,
                "questions": [{"index": q.get("index"), "content": q.get("content"),
                               "answerCount": q.get("answerCount"),
                               # `options` có thể thành object khi site đổi shape —
                               # lặp qua dict = lặp key (str) → .get AttributeError.
                               "options": [{"key": o.get("key"), "text": o.get("text")}
                                           for o in (q.get("options")
                                                     if isinstance(q.get("options"), list) else [])
                                           if isinstance(o, dict)]}
                              for q in qs if isinstance(q, dict)]}

    def _fetch_questions(self, aid: str, refs: list[Any],
                         retry: bool = True) -> tuple[list[dict], list[str]]:
        """Tải câu SONG SONG — tuần tự là đề cụt.

        Trước đây: 19 câu × tuần tự, mỗi câu chậm 2s = 38s > hạn 25s của
        `Api.open_attempt` ⇒ đề mở được 4/20 câu, `missing=16` ⇒ app từ chối
        nộp. Đây là lý do "thi ra chỉ có vài câu".

        Song song: mọi câu tải cùng lúc ⇒ thời gian = câu CHẬM NHẤT (~1 request),
        không phải tổng. Đề 20 câu xong trong ~2-3s thay vì 40s.

        `Session.deadline` là thread-local ⇒ worker phải kế thừa hạn của thread
        gọi, nếu không worker có deadline=0 ⇒ không hạn ⇒ treo vô hạn.
        """
        if not refs:
            return [], []
        from concurrent.futures import ThreadPoolExecutor
        try:
            dl = float(self.s.deadline or 0.0)
        except Exception:
            dl = 0.0
        base = f"{self.origin}/api/bff/quiz/attempts/{aid}/questions/"

        def one(ref):
            url = f"{base}{ref}?mode=view"
            if dl:
                try:
                    self.s.deadline = dl
                except Exception:
                    pass
            try:
                c, _, b = self.s.get(url, timeout=20)
            except Exception as e:
                return ref, None, type(e).__name__
            finally:
                if dl:
                    try:
                        self.s.deadline = 0.0
                    except Exception:
                        pass
            if c != 200:
                # code 0 ⇒ body chứa lý do (timeout / mạng / proxy)
                return ref, None, (b or f"HTTP {c}")[:120]
            try:
                qq = json.loads(b).get("question")
            except Exception:
                return ref, None, "server trả dữ liệu lỗi"
            if not isinstance(qq, dict):
                return ref, None, "thiếu câu trong phản hồi"
            return ref, qq, ""

        out: list[dict] = []
        errs: list[str] = []
        failed: list[Any] = []
        with ThreadPoolExecutor(max_workers=min(6, len(refs))) as ex:
            for ref, q, e in ex.map(one, refs):
                if q is None:
                    failed.append(ref)
                    errs.append(e)
                else:
                    out.append(q)
        # Thử LẠI 1 lần đúng những câu lỗi — lỗi mạng chớp tạm là phổ biến nhất
        # (1 câu hụt là mất cả đề: `submit` từ chối nộp khi thiếu câu).
        if failed and retry:
            got2, errs2 = self._fetch_questions(aid, failed, retry=False)
            if got2:
                out.extend(got2)
                errs = errs2 or errs
        return out, errs

    def submit(self, attempt, answers):
        if not isinstance(attempt, dict):
            attempt = {}
        aid = attempt.get("attemptId")
        if not aid:
            return {"ok": False, "msg": "thiếu mã bài thi — mở đề lại rồi nộp"}
        if attempt.get("missing"):
            # Đề đã tạo nhưng tải hụt câu: nộp bây giờ = điểm thấp chắc chắn, mà
            # app không biết nội dung các câu thiếu. Nói rõ để user làm nốt trên web.
            return {"ok": False,
                    "msg": f"đề mở thiếu {attempt['missing']} câu (server không trả đủ) — "
                           "KHÔNG nộp tự động để khỏi mất điểm. Mở trang thi trên web, "
                           "làm nốt rồi nộp ở đó."}
        if not isinstance(answers, dict):
            answers = {}
        qs = attempt.get("questions") or []
        # `missing` KHÔNG phải đường duy nhất tới đây: attempt do UI giữ lại, hoặc
        # đường "resume", không có key đó. `questionCount` thì luôn có từ
        # open_attempt ⇒ so số câu thật với số câu server nói; thiếu là TỪ CHỐI,
        # vì nộp đề 3/20 câu là mất lượt thật.
        total = attempt.get("questionCount")
        # `questionCount` là CHUỖI "20" là chuyện có thật (JSON/JS round-trip, và
        # attempt do UI giữ lại). isinstance(total, int) sai ⇒ guard bị BỎ QUA ⇒
        # nộp đề 3/20 câu. Ép chuỗi số, giống `index` ở dưới.
        if isinstance(total, str) and total.strip().isdigit():
            total = int(total)
        if (isinstance(total, int) and not isinstance(total, bool)
                and len(qs) < total):
            return {"ok": False,
                    "msg": f"đề chỉ có {len(qs)}/{total} câu — KHÔNG nộp tự động để "
                           "khỏi mất lượt. Mở trang thi trên web, làm nốt rồi nộp ở đó."}
        for i, q in enumerate(qs):
            # Dùng `index` của SERVER, không dùng vị trí trong list: nếu 1 câu
            # tải hụt (fetch lỗi), vị trí lệch → đáp án bị gửi cho câu KHÁC mà
            # app vẫn báo "nộp thành công".
            qi = q.get("index")
            # `index` là chuỗi ("5") là chuyện có thật khi server đổi JSON:
            # isinstance(...,int) sai ⇒ rơi về vị trí list ⇒ đáp án gửi cho câu
            # KHÁC mà vẫn báo "nộp thành công". Ép chuỗi số, còn lại TỪ CHỐI.
            if isinstance(qi, str) and qi.strip().isdigit():
                qi = int(qi)
            if not (isinstance(qi, int) and not isinstance(qi, bool)):
                return {"ok": False,
                        "msg": "server không trả số thứ tự câu (index) — không nộp để "
                               "tránh gửi đáp án sai câu. Mở trang thi kiểm tra."}
            key = answers.get(str(qi)) or answers.get(qi)
            if not key:
                return {"ok": False, "msg": f"thiếu đáp án câu {qi + 1}"}
            c, _, b = self.s.request(
                "PUT", f"{self.origin}/api/bff/quiz/attempts/{aid}/answers",
                json.dumps({"questionIndex": qi, "selectedOptions": [key]}).encode(),
                "application/json; charset=utf-8", self.origin + "/")
            if c not in (200, 204):
                # `partial` = các câu TRƯỚC đó đã lưu lên server ⇒ bài CÓ THỂ đã
                # lên một phần. Trả `ok:False` trần ⇒ UI cho user bấm "Nộp" lại ⇒
                # nộp 2 lần ⇒ mất lượt thật. Giữ user ở màn thi + nhắc MỞ
                # TRANG THI kiểm tra (ui/js/app.js xử lý `partial`).
                # Body thô ("HTTP 0", "ERR TimeoutError") dịch qua `_srv_msg`,
                # nhưng GIỮ "HTTP {c}" trong câu để vẫn đo được.
                return {"ok": False, "partial": True,
                        "msg": _fail_msg(f"câu {qi + 1}", c, b, 150)}
            # 200 KHÔNG phải bằng chứng đã ghi: server trả 200 kèm
            # `{"message":"Câu này đã hết giờ"}` (hoặc `{"error":...}`) khi câu bị
            # từ chối ⇒ app nộp tiếp và báo điểm cao hơn thực tế. Có lỗi = dừng.
            try:
                pd = json.loads(b or "")
            except Exception:
                pd = None
            pm = ((pd.get("message") or pd.get("error")) if isinstance(pd, dict) else None)
            if isinstance(pm, str) and pm.strip():
                return {"ok": False, "partial": True,
                        "msg": f"câu {qi + 1} bị server từ chối: {pm.strip()[:150]}. "
                               "MỞ TRANG THI kiểm tra trước khi nộp."}
        c, _, b = self.s.post_json(f"{self.origin}/api/bff/quiz/attempts/{aid}/submit", {},
                                   referer=self.origin + "/")
        if c not in (200, 201):
            # POST nộp hỏng ⇒ KHÔNG rõ bài đã lưu chưa ⇒ `partial` (giữ user
            # ở màn thi, nhắc MỞ TRANG THI kiểm tra) chứ không phải lỗi thường.
            return {"ok": False, "partial": True,
                    "msg": _fail_msg("nộp", c, b, 300)}
        try:
            r = json.loads(b or "")
        except Exception:
            r = None
        # HTTP 200 KHÔNG phải bằng chứng đã lưu: server trả HTML/rỗng (redirect login,
        # trang lỗi) vẫn là 200. Chỉ tin khi JSON có kết quả thật.
        if not isinstance(r, dict) or not any(
                k in r for k in ("correctCount", "questionCount", "submitted", "Submitted")):
            return {"ok": False, "partial": True,
                    "msg": "server không xác nhận đã nộp (trả về không phải kết quả bài). "
                           "MỞ TRANG THI kiểm tra trước khi nộp lại kẻo mất lượt."}
        # Có key KHÔNG phải bằng chứng: `{"submitted": false}` và
        # `{"correctCount": null}` vẫn là JSON đúng shape. Server nói CHƯA lưu thì
        # phải tin server — không được báo "None/None đúng" như thành công.
        sub = r.get("submitted", r.get("Submitted"))
        counted = all(isinstance(r.get(k), int) and not isinstance(r.get(k), bool)
                      for k in ("correctCount", "questionCount"))
        # Site có lúc ẩn điểm (`correctCount: null`) nhưng vẫn trả
        # `questionCount` > 0 = server đếm lại số câu của bài VỪA LƯU ⇒ đã ghi
        # bài. Coi là lỗi thì user tưởng chưa nộp, nộp lại, mất lượt.
        qc = r.get("questionCount")
        has_qc = isinstance(qc, int) and not isinstance(qc, bool) and qc > 0
        if ("submitted" in r or "Submitted" in r) and not sub:
            return {"ok": False, "partial": True,
                    "msg": "server báo CHƯA lưu bài (submitted=false). "
                           "MỞ TRANG THI kiểm tra trước khi nộp lại kẻo mất lượt."}
        if not sub and not counted and not has_qc:
            return {"ok": False, "partial": True,
                    "msg": "server không trả kết quả bài (correctCount/questionCount trống). "
                           "MỞ TRANG THI kiểm tra trước khi nộp lại kẻo mất lượt."}
        ms = r.get("durationMs")
        secs = round(ms / 1000, 1) if isinstance(ms, (int, float)) and not isinstance(ms, bool) else 0.0
        msg = (f"{r.get('correctCount')}/{r.get('questionCount')} đúng, {secs}s"
               if counted else f"nộp thành công, {secs}s")
        return {"ok": True, "msg": msg, "raw": r}

    def status(self):
        """Tuần thi hiện tại: currentWeek.endsAt. Guest cũng đọc được sau khi login."""
        if not self.acc.get("phone") or not self.acc.get("password"):
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": "chưa có tài khoản để đọc lịch tuần"}
        if not self._logged_in():
            r = self.login()
            if not r.get("ok"):
                return {"ok": False, "state": "unknown", "deadline": "",
                        "detail": "không đăng nhập được: " + str(r.get("msg"))[:80]}
        c, body = self._contest_info()
        if c != 200:
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": _srv_msg(c, body)}
        try:
            d = json.loads(body)
        except Exception:
            return {"ok": False, "state": "unknown", "deadline": "", "detail": _not_json(body)}
        if not isinstance(d, dict):
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": "JSON lạ (không phải object)"}
        wk = d.get("currentWeek")
        wk = wk if isinstance(wk, dict) else {}
        # `endsAt` là epoch SỐ (server đổi shape) ⇒ để nguyên số ⇒ `deadline`
        # nhận int ⇒ app_web.refresh_contests sort `deadline or "9999"` ⇒ so số
        # với chuỗi ⇒ TypeError ⇒ CẢ lần làm mới chết, không chỉ 1 cuộc thi.
        # Ép chuỗi: số thành "1799999999" ⇒ _parse_dt không parse được ⇒
        # state="unknown", deadline_text="" — đúng nghĩa "không đọc được hạn".
        raw = str(wk.get("endsAt") or "")
        left = d.get("attemptsLeft")
        # 'left' hiển thị thành pill riêng → detail chỉ giữ phần lịch
        if wk.get("weekNo"):
            detail = f"tuần {wk['weekNo']}"
        elif not raw:
            detail = "server chưa mở tuần mới"
        else:
            detail = ""
        return {"ok": bool(raw), "state": _state_of(raw), "deadline": raw,
                "deadline_text": vn_fmt(raw), "detail": detail,
                "weekNo": wk.get("weekNo"), "attemptsLeft": left,
                "left": (f"còn {left} lượt" if left else "hết lượt tuần này") if left is not None else ""}


# ============================================================ QĐND
class QDND(BaseContest):
    key = "qdnd"
    name = "Tìm hiểu pháp luật — Báo Quân đội nhân dân"
    origin = "https://tracnghiem.qdnd.vn"
    has_account = True
    has_essay = True
    notes = ("10 câu trắc nghiệm + 1 tự luận ≤500 từ. 2 lượt/kỳ (hết lượt là khoá). "
             "Từ 30/11/2026 trang KHÔNG còn nhúng đáp án đúng — app dùng kho đã học "
             "+ AI, có thể sai câu chưa gặp.")
    login_fields = [
        {"name": "email", "label": "Email", "type": "text"},
        {"name": "password", "label": "Mật khẩu", "type": "password"},
    ]
    required = ["email", "password"]

    def discover(self):
        """QDND chạy theo KỲ. Đọc trang chủ: 'KỲ THI THỨ n' + 'đến hết ngày DD/MM/YYYY'."""
        try:
            c, _, page = self.s.get(self.origin + "/", timeout=25)
        except Exception as e:
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": str(e)[:80]}
        if c != 200:
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": _http_msg(c)}
        txt = " ".join(re.sub(r"<[^>]+>", " ", page).split())
        mk = re.search(r"KỲ THI THỨ (\d+) NĂM (\d{4})", txt, re.I)
        md = re.search(r"đến hết ngày\s*(\d{1,2})/(\d{1,2})/(\d{4})", txt, re.I)
        raw = ""
        if md:
            d, mth, y = md.groups()
            raw = f"{y}-{int(mth):02d}-{int(d):02d}T16:59:00Z"        # 23:59 giờ VN
        if not mk and not raw:
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": "không thấy thông tin kỳ thi trên trang chủ"}
        no = mk.group(1) if mk else ""
        year = mk.group(2) if mk else ""
        rounds = []
        if no:
            rounds.append({"value": no,
                           "label": f"Kỳ {no}" + (f"/{year}" if year else "")
                                    + (f" — hết {vn_fmt(raw)}" if raw else ""),
                           "deadline": raw, "deadline_text": vn_fmt(raw),
                           "state": _state_of(raw),
                           "running": _state_of(raw) in ("active", "soon")})
        # Số lượt còn lại: `_left()` đã có sẵn nhưng status() CHƯA BAO GIỜ gọi
        # ⇒ UI luôn hiện trống cho QĐND, dù API trả được ("còn lượt"/"hết lượt").
        # Lỗi mạng ở bước này không được làm hỏng cả status → bọc try.
        left = ""
        try:
            left = self._left()
        except Exception:
            left = ""
        return {"ok": True, "rounds": rounds, "current": no, "left": left,
                "filled": {"round": no} if no else {},
                "detail": f"kỳ {no}" if no else "kỳ chưa rõ"}

    def login(self):
        email = self.acc.get("email") or ""
        pwd = self.acc.get("password") or ""
        if not email or not pwd:
            return {"ok": False, "msg": "thiếu email/mật khẩu"}
        c, _, page = self.s.get(self.origin + "/dang-nhap.html")
        if c != 200:
            return {"ok": False, "msg": f"không mở được trang đăng nhập (HTTP {c})"}

        def g(n):
            m = re.search(r'name="%s"[^>]*value="([^"]*)"' % n, page)
            return m.group(1) if m else ""

        fields = {
            "__VIEWSTATE": g("__VIEWSTATE"),
            "__VIEWSTATEGENERATOR": g("__VIEWSTATEGENERATOR"),
            "__EVENTVALIDATION": g("__EVENTVALIDATION"),
            "ctl00$ContentPlaceHolder1$ucLogin$txtEmail": email,
            "ctl00$ContentPlaceHolder1$ucLogin$txtPass": pwd,
            "ctl00$ContentPlaceHolder1$ucLogin$btnDangNhap": "Đăng nhập",
        }
        c2, url, body = self.s.post_form(self.origin + "/dang-nhap.html", fields,
                                         referer=self.origin + "/dang-nhap.html")
        if "Đăng nhập không thành công" in body:
            return {"ok": False, "msg": "sai email hoặc mật khẩu"}
        c3, _, vt = self.s.get(self.origin + "/vao-thi.html")
        m = re.search(r"var mathisinh\s*=\s*'?(\d+)", vt)
        if not m:
            return {"ok": False, "msg": "đăng nhập thất bại (không lấy được mã thí sinh)"}
        self.acc["memberId"] = int(m.group(1))
        # token GẮN VỚI PHIÊN: login mới = token mới. Cache cũ mà giữ thì mọi
        # POST sau sẽ 500.
        self._tok_cache = ""
        return {"ok": True, "msg": f"đăng nhập OK — mã thí sinh {self.acc['memberId']}"}

    def _has_session(self) -> bool:
        """Cookie không lưu qua lần chạy sau → phải thử mở trang thi mới biết còn phiên.
        Trang đã đăng nhập có nút 'Thoát'; trang khách thì không."""
        c, _, page = self.s.get(self.origin + "/vao-thi.html")
        if c != 200:
            return False
        return "Thoát" in page and "var mathisinh" in page

    def _token(self, force: bool = False) -> str:
        """Token chống gian lận của QĐND (từ 30/11/2026).

        Site thêm `/JS/exam-security.js?v=20261130`: một `$.ajaxPrefilter` gắn
        header `X-Exam-Token` vào MỌI POST tới `/ajax/apiservices.asmx/*`.
        Server kiểm ở `VNDNCN.Security.ExamAccess.Require`, thiếu/sai thì trả
        500 `{"Message":"Reload the exam page and try again."}` — thông báo đó
        là ngõ cụt giả, bấm lại bao nhiêu lần cũng 500.

        Token nằm trong `<meta ... id="ctl00_examRequestToken" content="...">`
        của trang đã đăng nhập, và GẮN VỚI PHIÊN (mỗi lần login token khác).
        """
        if self._tok_cache and not force:
            return self._tok_cache
        try:
            _, _, page = self.s.get(self.origin + "/vao-thi.html", timeout=25)
        except Exception:
            return ""
        m = (re.search(r'id="ctl00_examRequestToken"[^>]*content="([0-9A-Fa-f]+)"', page)
             or re.search(r'name="exam-request-token"\s+content="([0-9A-Fa-f]+)"', page))
        self._tok_cache = m.group(1) if m else ""
        return self._tok_cache

    def _api_post(self, path: str, raw: str, referer: str | None = None):
        """POST /ajax/apiservices.asmx/* kèm X-Exam-Token, tự thử lại 1 lần khi
        token hết hạn (server trả 500 'Reload the exam page')."""
        url = self.origin + "/ajax/apiservices.asmx/" + path
        ref = referer or (self.origin + "/vao-thi.html")
        tok = self._token()
        code, _, body = self.s.post_raw(url, raw, referer=ref,
                                        headers={"X-Exam-Token": tok} if tok else None)
        if code == 500 and "Reload the exam page" in (body or ""):
            # token cũ/hết phiên → lấy token mới rồi thử lại ĐÚNG MỘT lần
            tok = self._token(force=True)
            if tok:
                code, _, body = self.s.post_raw(url, raw, referer=ref,
                                                headers={"X-Exam-Token": tok})
        return code, body

    def open_attempt(self):
        mid = self.acc.get("memberId")
        # luôn xác thực lại phiên: memberId đã lưu KHÔNG có nghĩa cookie còn sống
        if not mid or not self._has_session():
            r = self.login()
            if not r.get("ok"):
                return r
            mid = self.acc.get("memberId")
        if not mid:
            return {"ok": False, "msg": "không lấy được mã thí sinh"}

        def api(path, raw, referer=None):
            # dùng _api_post: tự gắn X-Exam-Token + thử lại 1 lần khi token hết hạn
            code, body = self._api_post(path, raw, referer)
            return code, "", body

        # CHẶN TRƯỚC KHI POST: site KHÔNG cho mở đề khi `kiemtraduocphep` nói
        # hết lượt (JS của site kiểm rồi `return`). Code cũ vứt kết quả đi, vẫn
        # POST `updatethoigian...` → mở "đề ma" đã hết giờ và đốt lượt.
        left = self._left()
        if left != "còn lượt thi":
            # `_left()` trả "" cho 500 / HTML / body lạ ⇒ code cũ coi "không kiểm
            # tra được" là "được phép" rồi vẫn POST `updatethoigian…`, đúng cái
            # đốt lượt mà comment dưới đây nói đã chặn. Chỉ mở khi BIẾT còn lượt.
            return {"ok": False,
                    "msg": f"KHÔNG mở đề {self.name}: "
                           + (left or "chưa kiểm tra được số lượt còn lại "
                                      "(trang thi không trả lời)")
                           + ". Mở trang thi trên web để chắc chắn, rồi bấm Làm bài lại."}
        # ROOT CAUSE: API này cần trang thi đã được tải trong phiên (server trả
        # 500 "Reload the exam page and try again" nếu gọi trước). Tải trang
        # giới thiệu TRƯỚC để set state, rồi mới POST.
        self.s.get(self.origin + "/vao-thi.html")
        # %s không %d: `memberId` đọc lại từ accounts.json có thể là chuỗi → %d
        # ném TypeError giữa luồng mở đề (sau khi đã tốn công đăng nhập).
        _, _, kick = api("updatethoigianbatdaulambaitracnghiem", "{mathisinh:%s}" % mid)
        c, _, page = self.s.get(self.origin + "/lam-bai-thi.html")
        if c != 200 or "hdmadethi" not in page:
            # Trang KHÔNG có đề: phải nói RÕ lý do thay vì "HTTP 200".
            # Các lý do thật của trang thi: đã thi đủ 2 lần, chưa có cuộc thi,
            # hoặc phiên chưa sẵn sàng.
            emsg = ""
            try:
                if kick and "Message" in kick:
                    emsg = str(json.loads(kick).get("Message") or "")
            except Exception:
                emsg = (kick or "")[:120]
            low = (emsg or "").lower()
            if "reload" in low:
                why = "trang thi cần tải lại — bấm Làm bài lại lần nữa"
            elif "2" in emsg and "l" in low:
                why = "có thể đã dùng đủ 2 lượt thi của kỳ này"
            else:
                why = "kỳ này chưa mở đề (hoặc đã hết lượt thi)"
            return {"ok": False,
                    "msg": f"Chưa mở được đề {self.name} — {why}. "
                           f"Mở trang thi để kiểm tra, rồi bấm Làm bài lại."}

        def hid(name):
            m = re.search(r'id="%s"[^>]*value=["\']([^"\']*)' % name, page)
            if m:
                return m.group(1)
            m = re.search(r'id="%s"[^>]*>([^<]*)<' % name, page)
            return m.group(1).strip() if m else ""

        lan = hid("hdlanthi") or "1"
        made = hid("hdmadethi")
        made_tl = hid("hdmadethituluan")
        macau_tl_m = re.search(r'id="txtdapantuluan"[^>]*data-macauhoi="(\d+)"', page)
        macau_tl = macau_tl_m.group(1) if macau_tl_m else ""

        # Câu hỏi. TỪ 30/11/2026 trang BỎ `data-madapan` khỏi HTML (chống gian
        # lận) — trước đây đáp án đúng nằm sẵn trong input radio. Vẫn đọc
        # `madapan` nếu có (site có thể trả lại), nhưng KHÔNG được crash khi thiếu.
        qs: dict[str, dict] = {}
        # MÃI câu server ĐÃ render: `data-macauhoi` KHÔNG phải số ⇒ regex bên dưới
        # không khớp ⇒ câu biến mất khỏi `qs` ⇒ nộp thiếu mà vẫn báo thành công.
        # Đếm riêng để báo "mở thiếu N câu" (giống BHTG) và CHẶN nộp.
        seen_questions: set[str] = set()
        tags = re.findall(r'<input class="uk-radio hpc-cauhoitracnghiem"[^>]*>', page)
        for index, tag in enumerate(tags):
            mq = re.search(r'data-macauhoi="([^"]*)"', tag)
            mt = re.search(r'data-thutu="([^"]*)"', tag)
            # Dùng thứ tự câu để đếm được câu thiếu hẳn data-macauhoi; mỗi câu
            # có nhiều radio nên không thể đếm số input trực tiếp.
            identity = ("thutu:" + mt.group(1).strip() if mt and mt.group(1).strip()
                        else "qid:" + mq.group(1).strip() if mq and mq.group(1).strip()
                        else "unknown:" + str(index))
            seen_questions.add(identity)
            d = dict(re.findall(r'data-(\w+)="(\d+)"', tag))
            if "macauhoi" not in d or "thutu" not in d:
                continue
            q = qs.setdefault(d["macauhoi"], {"thutu": int(d["thutu"]),
                                              "madapan": d.get("madapan") or "",
                                              "opts": []})
            if d.get("luachon"):
                q["opts"].append(d["luachon"])
        if not qs:
            return {"ok": False,
                    "msg": "Trang đề không có câu hỏi nào (giao diện trang đã đổi). "
                           "Báo lại để cập nhật bộ xử lý QĐND."}

        # nội dung câu hỏi (text) — tách phần đề và phần từng phương án
        text = re.sub(r"<script.*?</script>", "", page, flags=re.S)
        import html as _h
        lines = [l.strip() for l in _h.unescape(re.sub(r"<[^>]+>", "\n", text)).split("\n")
                 if l.strip()]
        bodies: dict[int, list[str]] = {}
        cur = None
        for l in lines:
            m = re.match(r"^Câu (\d+)\s*[:.]\s*", l)
            if m:
                cur = int(m.group(1))
                bodies[cur] = [l[m.end():].strip()]
            elif cur and len(bodies[cur]) < 12:
                bodies[cur].append(l)

        OPT_RE = re.compile(r"^([A-D])\s*[.)]\s*(.+)$", re.S)

        def split_q(blk: list[str]) -> tuple[str, dict[str, str]]:
            """Trả (đề bài, {A: text, B: text...}) — cắt tại dòng bắt đầu bằng 'A.'"""
            stem, opts, cur_k = [], {}, None
            for line in blk:
                m = OPT_RE.match(line)
                if m and m.group(1) == "A" and not opts:
                    cur_k = "A"
                    opts["A"] = m.group(2).strip()
                    continue
                m = OPT_RE.match(line)
                if m and cur_k and m.group(1) in "ABCD":
                    cur_k = m.group(1)
                    opts[cur_k] = m.group(2).strip()
                    continue
                if cur_k:
                    opts[cur_k] = (opts.get(cur_k, "") + " " + line).strip()
                else:
                    stem.append(line)
            return " ".join(stem).strip(), opts

        questions = []
        for k, v in sorted(qs.items(), key=lambda x: x[1]["thutu"]):
            right = v["madapan"]
            try:
                correct_idx = v["opts"].index(right)
            except ValueError:
                correct_idx = -1
            stem, opt_texts = split_q(bodies.get(v["thutu"], []))
            questions.append({
                "thutu": v["thutu"],
                "macauhoi": k,
                "madapan": right,
                "options": [{"key": chr(65 + i), "id": oid,
                             "text": opt_texts.get(chr(65 + i), "")}
                            for i, oid in enumerate(v["opts"])],
                "correctKey": chr(65 + correct_idx) if correct_idx >= 0 else "",
                "text": stem[:900],
            })

        # câu hỏi tự luận
        essay_q = ""
        for l in lines:
            if "TỰ LUẬN" in l.upper():
                i = lines.index(l)
                for cand in lines[i:i + 6]:
                    if cand.lower().startswith("câu hỏi"):
                        essay_q = cand
                        break
                break

        # Câu hỏi đọc được nhưng KHÔNG đọc được đề bài (trang đổi cách render
        # "Câu n: ...") → app vẫn "mở đề OK" với 10 câu rỗng, AI/kho chọn bừa
        # ⇒ nộp sai mà không ai biết. Thà báo lỗi.
        # `any` là KHÔNG ĐỦ: 1 câu đọc được + 9 câu rỗng vẫn qua, và nộp xong báo
        # "10 câu" trong khi 9 câu đó do AI đoán mù. Đếm cho đủ.
        lost_stem = sum(1 for q in questions if not q["text"])
        if lost_stem:
            return {"ok": False,
                    "msg": f"{lost_stem}/{len(questions)} câu KHÔNG đọc được nội dung "
                           "(trang đổi giao diện) — nộp bây giờ là đoán mù nên app dừng. "
                           "Báo lại để cập nhật bộ xử lý QĐND."}

        # Không có `madapan` (site bỏ từ 30/11/2026) → app KHÔNG biết đáp án đúng.
        # Vẫn mở được đề + tự điền bằng kho/AI, nhưng phải nói rõ để user biết
        # app không "biết trước" đáp án nữa.
        no_key = any(not q.get("madapan") for q in questions)
        # Số câu server ĐÃ render (kể cả câu rớt) + số câu rớt ⇒ UI hiện băng đỏ
        # `#exam-warn` và `submit` chặn, giống BHTG. Đếm theo data-thutu (chung
        # cho mọi radio cùng câu) để bắt cả câu thiếu hẳn `data-macauhoi`.
        lost_q = len(seen_questions - {"thutu:" + str(q["thutu"]) for q in questions})
        return {"ok": True, "no_answer_key": no_key,
                "questionCount": len(seen_questions), "missing": lost_q,
                "lanthi": lan, "madethi": made, "madethituluan": made_tl,
                "macauhoituluan": macau_tl, "memberId": mid,
                "questions": questions, "essayQuestion": essay_q}

    def submit(self, attempt, answers):
        """Nộp bài QĐND.

        TỪ 30/11/2026 site đổi hẳn API: `exam-flow.js` gọi
        `POST /ajax/apiservices.asmx/SubmitExam` MỘT LẦN với cả bài, thay cho
        `nopbaithitracnghiem` từng câu + `updatelanthiduynhat`/`updatebaituluan`.
        Code cũ vẫn gọi API cũ ⇒ QĐND nộp bài KHÔNG BAO GIỜ chạy được, và vì
        `madapandung` bị gửi rỗng nên asmx trả 500 "Invalid JSON primitive: .".

        Shape thật (đọc từ JS của site):
            { examId, attemptNo,
              answers: [{QuestionId, AnswerId}],   # số, không phải chuỗi
              essayQuestionId, essayText }
        Thành công chỉ khi `response.d.Submitted` truthy — KHÔNG tin HTTP 200.
        """
        if not isinstance(attempt, dict):
            attempt = {}
        if not isinstance(answers, dict):
            answers = {}
        if attempt.get("missing"):
            # Đề server render N câu nhưng app đọc được < N ⇒ câu rớt KHÔNG có
            # trong `questions` ⇒ nộp đi là nộp thiếu mà vẫn báo "thành công".
            # QĐND chỉ 2 lượt/kỳ ⇒ mất câu = mất điểm im lặng. Chặn như BHTG.
            return {"ok": False,
                    "msg": f"đề mở thiếu {attempt['missing']} câu (server không trả đủ) — "
                           "KHÔNG nộp tự động để khỏi mất điểm. Mở trang thi trên web, "
                           "làm nốt rồi nộp ở đó."}
        exam_id = attempt.get("madethi") or attempt.get("examId")
        attempt_no = attempt.get("lanthi") or attempt.get("attemptNo")
        essay_qid = attempt.get("macauhoituluan") or 0

        # Dựng danh sách đáp án ĐÚNG SHAPE. Bỏ trống thì KHÔNG đưa vào mảng —
        # client thật cũng chỉ gửi câu đã chọn (`:checked`), và server từ chối
        # mảng có AnswerId rỗng/null.
        arr = []
        unmapped = 0
        for q in attempt.get("questions") or []:
            key = answers.get(str(q.get("thutu"))) or answers.get(q.get("thutu"))
            if not key:
                # câu bỏ trống là hợp lệ (client thật chỉ gửi câu :checked)
                continue
            qid = next((o["id"] for o in q.get("options") or [] if o.get("key") == key), None)
            # `macauhoi`/`id` là chuỗi đọc từ HTML: dùng int() trực tiếp thì 1 id
            # lạ (hoặc None) làm hỏng CẢ BÀI ngay trước khi nộp. Đếm lại để báo.
            if qid is None or not str(q.get("macauhoi", "")).isdigit() or not str(qid).isdigit():
                unmapped += 1
                continue
            arr.append({"QuestionId": int(q["macauhoi"]), "AnswerId": int(qid)})
        if unmapped:
            # Bỏ im lặng câu không map được = nộp thiếu câu mà vẫn báo "nộp thành
            # công — 9 câu". Lượt thi QĐND chỉ có 2/kỳ ⇒ dừng, đừng nộp.
            return {"ok": False,
                    "msg": f"{unmapped} câu không khớp được mã đáp án của trang "
                           "(giao diện đã đổi) — KHÔNG nộp để khỏi mất lượt. "
                           "Mở trang thi trên web và làm trực tiếp."}
        if not arr:
            # Không có câu nào để nộp (answers rỗng / sai khoá) ⇒ POST bài trắng
            # là mất 1 trong 2 lượt của kỳ. Chặn trước khi gọi server.
            return {"ok": False,
                    "msg": "không có đáp án nào để nộp — KHÔNG nộp bài trắng "
                           "(mất lượt). Kiểm tra lại rồi nộp."}
        if exam_id in (None, ""):
            return {"ok": False, "msg": "thiếu mã đề thi — mở đề lại rồi nộp"}

        # `essay` do JS gửi: 1.5 / True / list ⇒ `.strip()` ném AttributeError
        # ngay trước khi nộp (mất lượt vì không nộp được dù bài đã điền).
        _es = answers.get("essay")
        essay = (_es if isinstance(_es, str) else "").strip()
        payload = {
            "examId": int(exam_id) if str(exam_id).isdigit() else exam_id,
            "attemptNo": int(attempt_no) if str(attempt_no).isdigit() else attempt_no,
            "answers": arr,
            "essayQuestionId": int(essay_qid) if str(essay_qid).isdigit() else 0,
            "essayText": essay or None,
        }
        code, body = self._api_post("SubmitExam", json.dumps(payload, ensure_ascii=False),
                                    self.origin + "/lam-bai-thi.html")
        if code != 200:
            return {"ok": False,
                    "msg": f"nộp bài lỗi HTTP {code}: {(body or '')[:160]}"}
        # PHẢI xác nhận server ĐÃ LƯU. `d.Submitted` false = chưa lưu.
        try:
            d = json.loads(body or "{}").get("d") or {}
            if not isinstance(d, dict):
                d = {}
        except Exception:
            return {"ok": False, "partial": True,
                    "msg": "server trả về không đọc được — CHƯA chắc đã lưu bài. "
                           "Bấm Nộp lại, đừng đóng app."}
        if not d.get("Submitted"):
            return {"ok": False, "partial": True,
                    "msg": "server CHƯA xác nhận lưu bài (Submitted=false). "
                           "Bấm Nộp lại ngay — bài vẫn còn trên trang."}
        return {"ok": True,
                "msg": f"nộp thành công — {len(arr)} câu"
                       + (" + tự luận" if essay else ""),
                "submitted": True, "attemptNo": d.get("AttemptNo")}

    def status(self):
        """Trang chủ ghi: 'KỲ THI THỨ 8 NĂM 2026' + 'đến hết ngày 29/11/2026' + uk-countdown date."""
        try:
            c, _, page = self.s.get(self.origin + "/", timeout=25)
        except Exception as e:
            return {"ok": False, "state": "unknown", "deadline": "", "detail": str(e)[:80]}
        if c != 200:
            return {"ok": False, "state": "unknown", "deadline": "", "detail": _http_msg(c)}
        txt = re.sub(r"<[^>]+>", " ", page)
        txt = " ".join(txt.split())
        k = ""
        mk = re.search(r"KỲ THI THỨ (\d+) NĂM (\d{4})", txt, re.I)
        if mk:
            k = f"kỳ {mk.group(1)}"
        raw = ""
        # "đến hết ngày 29/11/2026" = 23:59 ngày đó → ưu tiên câu chữ, countdown chỉ là dự phòng
        md = re.search(r"đến hết ngày\s*(\d{1,2})/(\d{1,2})/(\d{4})", txt, re.I)
        if md:
            d, mth, y = md.groups()
            raw = f"{y}-{int(mth):02d}-{int(d):02d}T16:59:00Z"        # 23:59 giờ VN
        else:
            mc = re.search(r'uk-countdown="date:\s*(\d{4}-\d{2}-\d{2}T[\d:]+)', page)
            if mc:
                raw = mc.group(1) + "Z"
        return {"ok": bool(raw), "state": _state_of(raw), "deadline": raw,
                "deadline_text": vn_fmt(raw), "detail": k, "left": self._left()}

    def _left(self) -> str:
        """QDND chỉ có API 'được thi hay không', không trả số lượt đã dùng."""
        mid = self.acc.get("memberId")
        # PHẢI đảm bảo có PHIÊN trước khi gọi API: không có phiên thì không có
        # token → server trả 500 → hàm trả "" và UI im lặng mất thông tin lượt.
        if not mid or not self._has_session():
            r = self.login()
            if not r.get("ok"):
                return ""
            mid = self.acc.get("memberId")
        if not mid:
            return ""
        c, b = self._api_post("kiemtraduocphepthitracnghiem", "{mathisinh:%s}" % mid)
        if c != 200:
            return ""
        try:
            v = str(json.loads(b).get("d", "")).strip()
        except Exception:
            return ""
        return {"0": "còn lượt thi", "1": "đã thi đủ 2 lượt",
                "2": "chưa có kỳ thi nào"}.get(v, "")


# ============================================================ ATGT Dân trí
class ATGT(BaseContest):
    key = "atgt"
    name = "ATGT đường bộ — Báo Dân trí (2026)"
    origin = "https://antoangiaothong.dantri.com.vn"
    has_account = False
    has_essay = True
    notes = ("KHÔNG có tài khoản — chỉ cần Họ tên + SĐT + CCCD khi nộp. "
             "5 câu TN (5 phút, đồng hồ chạy ngay khi mở trang) + 3 câu tự luận video "
             "+ 1 câu góp ý. Nộp = POST cùng URL.")
    login_fields = [
        {"name": "fullName", "label": "Họ và tên", "type": "text"},
        {"name": "phone", "label": "Số điện thoại", "type": "text"},
        {"name": "cccd", "label": "Số CCCD", "type": "text"},
        {"name": "email", "label": "Email", "type": "email"},
        {"name": "unit", "label": "Đơn vị / Nơi cư trú", "type": "text"},
    ]
    # (đã bỏ `round_slugs` — code chết: discover() cào kỳ thật từ RSC payload,
    # còn UI lấy danh sách kỳ từ API `contest_form`. Bảng hard-code chỉ trôi lệch.)
    required = ["fullName", "phone", "cccd", "unit", "round"]
    auto_fields = ["round"]

    # ---------- dò TẤT CẢ kỳ trong payload RSC
    def _rounds_from_home(self):
        """Trả (list kỳ, lỗi). Mỗi kỳ: value=slug, deadline, running."""
        try:
            c, _, page = self.s.get(self.origin + "/", timeout=30)
        except Exception as e:
            return [], str(e)[:80]
        if c != 200:
            return [], _http_msg(c)
        found: dict[str, dict] = {}
        pat = (r'\\"slug\\":\\"([^"\\]+)\\",\\"startedAt\\":\\"([^"\\]+)\\",'
               r'\\"endedAt\\":\\"([^"\\]+)\\".{0,160}?\\"isRunning\\":(true|false)')
        for m in re.finditer(pat, page):
            slug, st, en, running = m.groups()
            found[slug] = {"slug": slug, "start": st, "end": en,
                           "running": running == "true"}
        # payload có thể bị escape khác nhau -> thử bản không escape
        if not found:
            pat2 = (r'"slug":"([^"]+)","startedAt":"([^"]+)","endedAt":"([^"]+)"'
                    r'.{0,160}?"isRunning":(true|false)')
            for m in re.finditer(pat2, page):
                slug, st, en, running = m.groups()
                found[slug] = {"slug": slug, "start": st, "end": en,
                               "running": running == "true"}
        if not found:
            return [], "không thấy kỳ thi trong payload"

        out = []
        for rec in sorted(found.values(), key=lambda r: r["end"]):
            slug = rec["slug"]
            mm = re.search(r"thang-(\d+)-(\d{4})", slug)
            tag = f"Kỳ tháng {mm.group(1)}/{mm.group(2)}" if mm else slug
            st = _state_of(rec["end"])
            out.append({"value": slug,
                        "label": f"{tag} — {vn_fmt(rec['end']) or '?'}"
                                 + ("  (đang chạy)" if rec["running"] else ""),
                        "deadline": rec["end"], "deadline_text": vn_fmt(rec["end"]),
                        "state": st, "running": rec["running"],
                        "start": rec["start"]})
        # đang chạy lên đầu, rồi hạn gần nhất
        out.sort(key=lambda r: (not r["running"], r["deadline"] or ""), reverse=False)
        return out, ""

    def discover(self):
        rounds, err = self._rounds_from_home()
        if not rounds:
            return {"ok": False, "rounds": [], "current": "", "filled": {},
                    "detail": err}
        run = next((r for r in rounds if r["running"]), None)
        pick = run or max(rounds, key=lambda r: r["deadline"] or "")
        return {"ok": True, "rounds": rounds, "current": pick["value"],
                "filled": {"round": pick["value"]},
                "detail": (pick["label"].split(" — ")[0]
                           + (" (đang chạy)" if pick["running"] else " (kỳ gần nhất)"))}

    def login(self):
        # không có tài khoản — chỉ kiểm tra trang mở được
        c, _, _ = self.s.get(self.origin + "/", timeout=20)
        return {"ok": c == 200, "msg": "trang thi mở được" if c == 200 else _http_msg(c)}

    def status(self):
        """Trang chủ chứa payload RSC với contests[]: slug, startedAt, endedAt, isRunning."""
        try:
            c, _, page = self.s.get(self.origin + "/", timeout=30)
        except Exception as e:
            return {"ok": False, "state": "unknown", "deadline": "", "detail": str(e)[:80]}
        if c != 200:
            return {"ok": False, "state": "unknown", "deadline": "", "detail": _http_msg(c)}

        pick = None
        for m in re.finditer(r'\\"slug\\":\\"([^"\\]+)\\",\\"startedAt\\":\\"([^"\\]+)\\",'
                             r'\\"endedAt\\":\\"([^"\\]+)\\".{0,160}?\\"isRunning\\":(true|false)', page):
            slug, st, en, running = m.groups()
            rec = {"slug": slug, "start": st, "end": en, "running": running == "true"}
            # ưu tiên kỳ đang chạy; nếu không có thì kỳ có hạn gần nhất
            if rec["running"]:
                pick = rec
                break
            if not pick or (rec["end"] > pick["end"]):
                pick = rec
        if not pick:
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": "không thấy kỳ thi trong payload"}

        raw = pick["end"]
        st = _state_of(raw)
        mm = re.search(r"thang-(\d+)-(\d{4})", pick["slug"])
        detail = f"kỳ {mm.group(1)}/{mm.group(2)}" if mm else pick["slug"]
        return {"ok": True, "state": st, "deadline": raw, "deadline_text": vn_fmt(raw),
                "detail": detail, "slug": pick["slug"], "running": pick["running"]}

    def open_attempt(self):
        slug = self.acc.get("round") or "thi-trac-nghiem-atgt-thang-11-2026"
        url = f"{self.origin}/bai-thi/{slug}"
        c, _, page = self.s.get(url)
        if c != 200:
            return {"ok": False, "msg": _http_msg(c) + f" (khi mở {slug})"}
        quizz = _rsc_extract_quizz(page)
        if not isinstance(quizz, dict):
            return {"ok": False, "msg": "không trích được dữ liệu bài thi từ payload"}
        if not isinstance(quizz.get("questions"), list):
            return {"ok": False, "msg": "payload bài thi không có danh sách câu hỏi (trang đổi giao diện)"}
        mc, essays = [], []
        for q in quizz["questions"]:
            if not isinstance(q, dict):
                continue
            content = q.get("content") or ""
            item = {"id": q.get("id"), "type": q.get("type"), "title": q.get("title"),
                    "content": content,
                    "media": bool(re.search(r"<(img|video|figure)", content)),
                    "options": [{"id": o.get("id"), "text": o.get("text"),
                                 "image": o.get("image")}
                                for o in (q.get("options") or []) if isinstance(o, dict)]}
            # Phân loại theo CÓ OPTIONS, không theo đúng chuỗi "multiple-choice":
            # server đổi tên type ("multiple_choice", "multipleChoice") ⇒ MC rơi
            # vào essays ⇒ không có "id" ⇒ bị lọc khỏi bằng chứng nộp ⇒ server
            # KHÔNG ghi câu đó mà app vẫn báo "nộp thành công".
            t = str(q.get("type") or "").lower().replace("_", "-").replace(" ", "-")
            is_essay = "essay" in t
            is_mc = (not is_essay) and (bool(item["options"])
                                       or "multiple" in t or "choice" in t)
            (mc if is_mc else essays).append(item)
        cfg = quizz.get("config")
        if not mc and not essays:
            # payload còn nhưng câu hỏi đổi tên/kiểu → list rỗng. Trả ok:True ở đây
            # là báo "mở được đề" với 0 câu, user bấm nộp và mất lượt.
            return {"ok": False,
                    "msg": "payload có bài thi nhưng 0 câu đọc được (trang đổi cấu trúc) — "
                           "báo lại để cập nhật bộ xử lý ATGT."}
        return {"ok": True, "slug": slug, "url": url, "quizz": quizz,
                "multipleChoice": mc, "essays": essays,
                "part": (cfg.get("part") if isinstance(cfg, dict) else None)}

    def _action_id(self, page: str = "") -> str:
        """ID Server Action `postQuizzResult` của Next.js (ATGT).

        ATGT là Next.js App Router: nộp bài KHÔNG phải POST JSON thường mà là
        Server Action — `POST` kèm header `Next-Action: <40 hex>`. Thiếu header
        đó, Next coi là page request và **trả lại nguyên trang HTML với HTTP
        200** ⇒ app tưởng đã nộp nhưng thực ra không gửi gì.

        ID nằm trong chunk JS (KHÔNG có trong HTML) và **đổi mỗi lần deploy**
        ⇒ phải dò lại lúc chạy, hard-code là chết.
        """
        if self._act_cache:
            return self._act_cache
        if not page:
            # submit() gọi không truyền page → tự tải trang thi để có danh sách chunk.
            slug = getattr(self, "_slug_hint", "") or ""
            try:
                _, _, page = self.s.get(
                    self.origin + (f"/bai-thi/{slug}" if slug else "/"), timeout=25)
            except Exception:
                return ""
        seen = set()
        scripts = re.findall(r'src="(/_next/static/[^"]+\.js)"', page or "")
        if not scripts:
            return ""
        # Dò tối đa 24 chunk, mỗi chunk timeout=25 ⇒ site treo giữa chừng thì
        # user đứng 24*25 = 600s không có phản hồi. Đo được: 25.0s/chunk
        # (tar-pit), 2 chunk = 50.0s. Đặt TRẦN cho cả lượt dò và cắt timeout
        # theo phần còn lại ⇒ treo 24 chunk cũng dừng ở ~45s.
        # ponytail: trần 45s cho CẢ lượt dò; nâng cấp khi nhiều site dùng
        # Next.js — tải song song các chunk thay vì tuần tự.
        import time as _t
        t_end = _t.monotonic() + 45.0
        for src in scripts[:24]:
            if src in seen:
                continue
            seen.add(src)
            left = t_end - _t.monotonic()
            if left <= 1.0:
                break
            try:
                _, _, js = self.s.get(self.origin + src,
                                      timeout=max(1, min(25, int(left))))
            except Exception:
                continue
            # dạng thật trong chunk: `.createServerReference)("604324ec...",
            #   o1.callServer,void 0,o1.findSourceMapURL,"postQuizzResult")`
            m = re.search(r'"([0-9a-f]{40,44})"[^;]{0,80}?"postQuizzResult"', js or "")
            if m:
                self._act_cache = m.group(1)
                return self._act_cache
        return ""

    def submit(self, attempt, answers):
        slug = (attempt if isinstance(attempt, dict) else {}).get("slug")
        if not slug:
            return {"ok": False, "msg": "thiếu mã kỳ thi — mở đề lại rồi nộp"}
        if not isinstance(answers, dict):
            return {"ok": False, "msg": "dữ liệu đáp án hỏng — mở lại đề rồi nộp"}
        url = f"{self.origin}/bai-thi/{slug}"

        def field(k):
            # accounts.json do user sửa tay: số/khoảng trắng → `.strip()` ném
            # AttributeError NGAY trước khi nộp, mất lượt dù bài đã điền xong.
            v = self.acc.get(k)
            return str(v if isinstance(v, (str, int, float)) else "").strip()

        missing = [n for n, k in (("Họ tên", "fullName"), ("SĐT", "phone"), ("CCCD", "cccd"))
                   if not field(k)]
        if missing:
            return {"ok": False, "msg": "thiếu " + ", ".join(missing)}

        # TỰ LUẬN phải nằm TRONG `answers` dạng {qid: {text: "..."}}, KHÔNG
        # phải field `essays` top-level. Đã đo: gửi `essays={312:"MARKER"}` →
        # server trả `data.essays=null`, marker KHÔNG được ghi; gửi trong
        # `answers` → ghi thật. 4 câu tự luận ATGT trước đây mất im lặng.
        raw_ans = answers.get("answers")
        ans = dict(raw_ans) if isinstance(raw_ans, dict) else {}
        es = answers.get("essays") or {}
        if not isinstance(es, dict):
            es = {}
        for k, v in (es or {}).items():
            if isinstance(v, dict):
                v = v.get("text") or ""
            txt = str(v or "").strip()
            if txt:
                ans[str(k)] = {"text": txt}
        if not es:
            # `essay` do JS gửi: 1.5 / True / list ⇒ `.strip()` ném giữa lúc nộp.
            _solo = answers.get("essay")
            if isinstance(_solo, str) and _solo.strip():
                ans["essay"] = {"text": _solo}
        payload = {
            "answers": ans,
            "fullName": field("fullName"),
            "phoneNumber": field("phone"),
            "identityNumber": field("cccd"),
            "unitWorking": field("unit") or "Sơn La",
            # `email` phải là null khi rỗng — client thật làm vậy; gửi "" có thể
            # bị validate sai.
            "email": field("email") or None,
            # 3 field client thật LUÔN gửi mà app từng thiếu:
            "commitment": True,
            "examTime": (answers.get("examTime") if isinstance(answers.get("examTime"), int)
                         and not isinstance(answers.get("examTime"), bool)
                         and 0 <= answers.get("examTime") <= 86400 else 0),
            "metadata": {"unitWorking": field("unit") or "Sơn La"},
        }
        # (tự luận đã gộp vào `answers` ở trên — KHÔNG gửi field `essays`
        #  top-level nữa: server bỏ qua, xem chú thích đầu hàm.)
        body = json.dumps([slug, payload], ensure_ascii=False).encode()
        # ATGT là Next.js App Router: nộp bài = SERVER ACTION, không phải POST
        # JSON thường. Thiếu header `Next-Action` thì Next coi là page request
        # và trả lại NGUYÊN TRANG HTML với HTTP 200 (sha256 trùng khít GET) —
        # app tưởng nộp xong nhưng thực ra chưa gửi gì. Đã đo được điều này.
        self._slug_hint = slug
        # Tải trang thi để lấy danh sách chunk rồi dò action id TRÊN CHÍNH trang đó.
        pc, _, _page = self.s.get(url, timeout=25)
        if pc != 200:
            # Site chết / mạng chết: KHÔNG đổ lỗi "trang đổi giao diện" (user sẽ
            # đi sửa code trong khi thực ra chỉ là trang không trả lời).
            return {"ok": False,
                    "msg": "không tải được trang thi để nộp — " + _http_msg(pc)}
        act = self._action_id(_page)
        if not act:
            return {"ok": False,
                    "msg": "không dò được mã nộp bài của trang (trang đổi giao diện). "
                           "Mở trang thi bằng trình duyệt để nộp tay."}
        c, _, resp = self.s.request(
            "POST", url, body, "text/plain;charset=UTF-8", referer=url, timeout=60,
            headers={"Next-Action": act, "Accept": "text/x-component"})
        rl = resp if isinstance(resp, str) else ""
        # Parse RSC theo từng event; KHÔNG tìm `"id":...` trong toàn payload.
        # HTML cũng có thể chứa id nhưng không phải bằng chứng nộp bài.
        events = []
        decoder = json.JSONDecoder()
        for line in rl.splitlines():
            line = line.lstrip()
            if not line:
                continue
            try:
                # "12:payload" — nhưng dòng chỉ có số ("123") không có ':' ⇒
                # split(...)[1] ném IndexError ĐÚNG SAU KHI đã POST bài.
                head, sep, tail = line.partition(":")
                if sep and head.isdigit():
                    line = tail.lstrip()
                if line.startswith(("{", "[")):
                    events.append(decoder.raw_decode(line)[0])
            except (ValueError, TypeError):
                pass
        def records(obj):
            if isinstance(obj, dict):
                yield obj
                for value in obj.values():
                    yield from records(value)
            elif isinstance(obj, list):
                for value in obj:
                    yield from records(value)
        if any("error" in record and record["error"] is not None
               for event in events for record in records(event)):
            return {"ok": False, "msg": "trang thi trả lỗi — chưa xác nhận đã nộp. Kiểm tra lại trên web."}
        selected = {str(qid): {"id": a.get("id"), "text": a.get("text")}
                    for qid, a in ans.items() if isinstance(a, dict) and a.get("id") is not None}
        echoed = []
        for event in events:
            for record in records(event):
                for qid, value in (record.get("answers") or {}).items():
                    if isinstance(value, dict) and qid in selected:
                        if (value.get("id") == selected[qid]["id"]
                                and (not selected[qid]["text"]
                                     or value.get("text") == selected[qid]["text"])):
                            echoed.append(qid)
        # So ĐỦ mọi đáp án đã gửi, không chỉ 6 câu đầu: server echo 6/8 vẫn được
        # coi là "nộp thành công" ⇒ nộp thiếu mà báo xong. Đề ATGT hiện 5 câu nên
        # `[:6]` chưa gây hại, nhưng nó là đúng lớp lỗi này.
        echoed = bool(selected) and set(echoed) >= set(selected)
        if c == 200 and echoed:
            return {"ok": True, "msg": "nộp thành công", "raw_len": len(resp),
                    "error_null": True, "echoed": echoed, "raw": rl[-1600:]}
        # Không thấy echo = có thể site vừa deploy, action id cũ. Xoá cache để lần
        # bấm lại dò id mới; KHÔNG tự retry ngay (sẽ nộp 2 lần).
        self._act_cache = ""
        # `partial`: action đã POST, server có nhận hay không chưa rõ ⇒ user phải
        # ở lại màn thi (UI chỉ giữ attempt khi `r.partial`, app.js:1402). Thiếu
        # cờ này thì UI coi là lỗi thường và nộp lại ⇒ mất lượt.
        return {"ok": False, "partial": True, "raw_len": len(resp),
                "msg": "chưa rõ đã nộp được chưa — trang không trả đúng bằng chứng đáp án. "
                       "MỞ TRANG THI KIỂM TRA LẠI trước khi làm lại kẻo mất lượt."}


def _rsc_extract_quizz(page: str) -> dict | None:
    """Next.js RSC payload: self.__next_f.push([1,"..."]) → tìm \"quizz\":{...}"""
    chunks = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', page, re.S)
    if not chunks:
        return None
    blob = "".join(chunks)
    # Hai kiểu payload, hai đường giải KHÁC nhau:
    #   - UTF-8 thật (Next hiện tại): ký tự multi-byte bị đọc thành latin-1 ⇒ phải
    #     đi qua latin1 rồi decode utf-8 lần nữa mới ra đúng.
    #   - \uXXXX escape: `unicode_escape` là đủ; đem encode latin1 sau đó thì
    #     ném UnicodeEncodeError (ký tự > U+00FF) ⇒ blob giữ nguyên dấu `\"` ⇒
    #     không tìm thấy `"quizz":` ⇒ ATGT báo "không trích được dữ liệu bài thi"
    #     dù trang hoàn toàn bình thường.
    # Nếu blob KHÔNG escape thì giữ nguyên đường cũ ⇒ qhash của kho đáp án ATGT
    # đang có không bị đổi (mọi entry cũ vẫn khớp).
    # ponytail: quyết định theo CẢ blob; chunk trộn lẫn hai kiểu (escape một
    # phần) vẫn lệch — nâng cấp bằng cách giải từng chuỗi JSON nếu gặp thật.
    try:
        once = blob.encode().decode("unicode_escape")
    except Exception:
        once = blob
    if "\\u" in blob:
        blob = once
    else:
        try:
            blob = once.encode("latin1").decode("utf-8", "replace")
        except UnicodeEncodeError:
            blob = once
    i = blob.find('"quizz":')
    if i < 0:
        return None
    i += len('"quizz":')
    depth, start = 0, i
    for j in range(i, len(blob)):
        if blob[j] == "{":
            depth += 1
        elif blob[j] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(blob[start:j + 1])
                except Exception:
                    return None
    return None


# ============================================================ cuộc thi thêm từ nút Quét
class AddedContest(BaseContest):
    """Cuộc thi do người dùng thêm từ kết quả quét — KHÔNG có adapter riêng.

    Chức năng: hiện trong danh sách, dò hạn thật từ trang, mở trang thi bằng
    trình duyệt. KHÔNG tự đăng nhập / lấy đề / nộp bài — muốn vậy phải viết
    adapter Python riêng (login_fields, open_attempt, submit).
    """

    has_account = False
    has_essay = False
    full = False
    persist = True

    def __init__(self, session: Session, account: dict[str, Any]):
        super().__init__(session, account)
        key = str(account.get("key") or "")
        meta: dict[str, Any] = {}
        if not (account.get("name") and account.get("url")):
            try:
                from .custom import load as _load_custom
                meta = next((i for i in _load_custom()
                             if i["key"] == (key or getattr(type(self), "key", ""))), {})
            except Exception:
                meta = {}
        self.key = key or str(meta.get("key") or getattr(type(self), "key", ""))
        self.name = str(account.get("name") or meta.get("name") or self.key or "Cuộc thi")
        self.origin = str(account.get("url") or meta.get("url") or "")
        self.notes = str(account.get("notes") or meta.get("notes") or "Thêm từ kết quả quét.")
        self.login_fields = []

    def login(self):
        return {"ok": True, "msg": "không cần đăng nhập — mở trang thi bằng trình duyệt"}

    def open_attempt(self):
        return {"ok": False, "msg": "Cuộc thi này chưa có adapter tự động. "
                                    "Bấm “Mở trang thi” để làm bài trực tiếp trên web."}

    def submit(self, attempt, answers):
        return {"ok": False, "msg": "chưa hỗ trợ nộp tự động cho cuộc thi này"}

    def status(self):
        """Dò hạn bằng cách tải trang và tìm cụm ngày tháng."""
        from .scanner import _text_of, deadline_hint
        if not self.origin:
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": "chưa có địa chỉ trang"}
        try:
            c, _, body = self.s.get(self.origin, timeout=25)
        except Exception as e:
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": "lỗi khi dò trang thi"}
        if c != 200:
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": _http_msg(c)}
        text = _text_of(body)[:20000]
        raw = ""
        # 1) mẫu "hạn nộp/đăng ký ... DD/MM/YYYY" (deadline_hint đọc được cả
        #    dấu gạch ngang, nên mẫu "30-12-2026" cũng bắt được)
        hint = deadline_hint(text)
        m_hint = re.search(
            r"hạn\s*(?:nộp|dự\s*thi|gửi\s*bài|nhận\s*bài|đăng\s*ký)[^.]{0,60}?"
            r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text, re.I)
        if m_hint:
            d, mo, y = m_hint.groups()
            raw = f"{y}-{int(mo):02d}-{int(d):02d}T16:59:00Z"
        # 2) mẫu "Từ DD/MM/YYYY đến DD/MM/YYYY" -> lấy ngày sau
        else:
            m = re.search(r"từ\s*\d{1,2}/\d{1,2}/\d{4}\s*(?:đến|tới|-)\s*"
                          r"(\d{1,2})/(\d{1,2})/(\d{4})", text, re.I)
            if m:
                d, mo, y = m.groups()
                raw = f"{y}-{int(mo):02d}-{int(d):02d}T16:59:00Z"
            else:
                # 3) ngày lớn nhất trong trang (thô, chỉ để tham khảo)
                #    so sánh theo SỐ, không theo chuỗi — "9" > "12" sai
                ds = re.findall(r"(\d{1,2})/(\d{1,2})/(20\d{2})", text)
                if ds:
                    d, mo, y = max(ds, key=lambda x: (int(x[2]), int(x[1]), int(x[0])))
                    raw = f"{y}-{int(mo):02d}-{int(d):02d}T16:59:00Z"
        if not raw:
            return {"ok": False, "state": "unknown", "deadline": "",
                    "detail": "không đọc được hạn trên trang" + (f" ({hint})" if hint else "")}
        st = _state_of(raw)
        return {"ok": True, "state": st, "deadline": raw,
                "deadline_text": vn_fmt(raw),
                "detail": "hạn đọc từ trang (chưa có adapter tự động)"}


# ============================================================ đăng ký
REGISTRY: dict[str, type[BaseContest]] = {
    BHTG.key: BHTG,
    QDND.key: QDND,
    ATGT.key: ATGT,
}


def _slugify_key(url: str) -> str:
    """https://abc.gov.vn/thi -> 'abc_gov_vn_thi' (dùng làm key ổn định).

    CÓ KÈM PATH vì nhiều cổng có nhiều cuộc thi trên cùng domain
    (`/thi?k=1` vs `/thi?k=2`) — nếu chỉ lấy host thì 2 cuộc thi đó trùng key
    và cái thứ hai không thêm được.
    Giữ DẤU GẠCH NGANG trong host: nếu gộp '-' và '.' cùng thành '_' thì
    'a-b.example.org' và 'a.b.example.org' cùng ra 1 key.
    """
    from urllib.parse import urlparse
    p = urlparse(url)
    host = (p.netloc or url).lower()
    host = re.sub(r"[^a-z0-9.\-]+", "_", host).replace(".", "_")
    path = re.sub(r"[^a-z0-9]+", "_", (p.path or "").lower()).strip("_")
    base = host.strip("_")
    if path:
        base = f"{base}_{path}"
    return base[:40] or "cuocthi"


def register_added(items: list[dict[str, Any]]) -> list[str]:
    """Nạp các cuộc thi 'thêm từ quét' vào REGISTRY. Trả danh sách key đã bỏ qua."""
    skipped = []
    for it in items or []:
        if not isinstance(it, dict):
            continue        # data/contests.json hỏng 1 entry không được làm chết boot
        url = str(it.get("url") or "").strip()
        if not url:
            continue
        key = str(it.get("key") or _slugify_key(url))
        if key in REGISTRY:          # trùng adapter thật -> không ghi đè
            skipped.append(key)
            continue
        REGISTRY[key] = type("Added_" + key, (AddedContest,), {"key": key})
    return skipped


def get_contest(key: str, session: Session, account: dict) -> BaseContest:
    cls = REGISTRY.get(key)
    if not cls:
        raise KeyError(f"không có cuộc thi '{key}'")
    return cls(session, account)


def all_contests() -> list[dict]:
    out = []
    # đọc data/contests.json 1 LẦN ra ngoài vòng lặp (trước đây mỗi cuộc
    # thi tự thêm là 1 lần đọc+parse lại file)
    try:
        from .custom import load as _load_custom
        # bỏ entry không phải dict: `i["key"]` trên entry hỏng ném TypeError
        # → all_contests() chết ⇒ danh sách cuộc thi trắng cả app
        _added = {i["key"]: i for i in _load_custom() if isinstance(i, dict) and i.get("key")}
    except Exception:
        _added = {}
    # chụp snapshot: register_added() có thể thêm key vào REGISTRY trong lúc
    # đang duyệt → "dictionary changed size during iteration"
    for key, cls in list(REGISTRY.items()):
        if getattr(cls, "persist", False):
            # cuộc thi tự thêm: name/origin nằm trong data/contests.json
            meta = _added.get(key, {})
            out.append({
                "key": key,
                "name": meta.get("name") or key,
                "origin": meta.get("url") or "",
                "has_account": False, "has_essay": False,
                "notes": meta.get("notes") or "",
                "login_fields": [], "required": [], "auto_fields": [],
                "full": False,
                "added": True,
            })
            continue
        dummy = cls.__new__(cls)
        dummy.acc = {}
        dummy.s = None
        d = cls.describe(dummy)
        d["added"] = False
        out.append(d)
    return out
