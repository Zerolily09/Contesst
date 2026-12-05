"""
ContestHub — quét cuộc thi mới.

Luồng: tìm kiếm (DuckDuckGo HTML) → bóc URL thật → lọc trùng với cuộc thi đã có
→ tải trang → chấm điểm heuristic → (tuỳ chọn) nhờ AI phán "có phù hợp để đưa
vào app không".

Chỉ dùng HTTP thuần (urllib) để app không phụ thuộc trình duyệt.
"""
from __future__ import annotations

import datetime
import json
import re
import time
from typing import Any
from urllib.parse import parse_qs, quote, urlparse

from .store import Session, ai_complete

# ---------------------------------------------------------------- cấu hình
# host của những cuộc thi app đã có → không báo lại là "mới"
KNOWN_HOSTS = {
    "cuocthi.div.gov.vn",
    "tracnghiem.qdnd.vn",
    "antoangiaothong.dantri.com.vn",
}

# Host CHẮC CHẮN không phải cuộc thi trực tuyến — loại NGAY ở bước tìm kiếm,
# không tải trang (máy tìm kiếm hay trả kết quả lung tung: từ điển, sửa lỗi
# Bluetooth, báo, sàn TMĐT). So khớp theo ĐUÔI để bắt cả subdomain.
BLOCKED_HOSTS = (
    # từ điển / tra cứu
    "vtudien.com", "hvdic.thivien.net", "tudientiengviet.org", "tratu",
    # công nghệ / sửa lỗi / review
    "asus.com", "thegioididong.com", "pchardwarepro.com", "mundowin.com",
    "tritienlaptop.com", "mytour.vn", "vietjack.com", "quantrimang.com",
    # sàn TMĐT / mạng xã hội / video
    "shopee.vn", "lazada.vn", "tiki.vn", "facebook.com", "youtube.com",
    "tiktok.com", "zalo.me",
)


def _is_blocked(url: str) -> bool:
    """True nếu host nằm trong danh sách rác (khớp cả subdomain)."""
    h = urlparse(url).netloc.lower()
    if h.startswith("www."):
        h = h[4:]
    return any(h == b or h.endswith("." + b) for b in BLOCKED_HOSTS)

# Chủ đề app quan tâm. Mỗi truy vấn là 1 lần gọi DDG.
# Năm/tháng lấy theo máy đang chạy — hard-code 2026 sẽ hỏng sang năm sau.
_NOW = datetime.date.today()
CURRENT_YEAR = _NOW.year
CURRENT_MONTH = _NOW.month
QUERIES = [
    f"cuộc thi trực tuyến tìm hiểu pháp luật năm {CURRENT_YEAR}",
    f"cuộc thi trắc nghiệm trực tuyến tìm hiểu pháp luật {CURRENT_YEAR} dự thi",
    f"cuộc thi tìm hiểu an toàn giao thông trực tuyến {CURRENT_YEAR}",
    f"hội thi trực tuyến tìm hiểu luật {CURRENT_YEAR} có giải thưởng",
    f"cuộc thi trực tuyến tìm hiểu pháp luật tháng {CURRENT_MONTH} {CURRENT_YEAR}",
]

# Dấu hiệu một trang là cuộc thi trực tuyến (cộng điểm)
POSITIVE = [
    (r"cuộc\s+thi", 3), (r"trực\s+tuyến", 2), (r"dự\s+thi", 2),
    (r"thể\s+lệ", 3), (r"giải\s+thưởng", 2), (r"trắc\s+nghiệm", 2),
    (r"đăng\s+ký", 1), (r"hạn\s+(nộp|dự|gửi|nhận)", 3), (r"bài\s+thi", 2),
    (r"thí\s+sinh", 2), (r"người\s+dự\s+thi", 2),
]

# Dấu hiệu không phải / không dùng được (trừ điểm mạnh)
NEGATIVE = [
    (r"bảo\s+trì|đang\s+nâng\s+cấp|system\s+maintenance", -12),
    (r"404|không\s+tìm\s+thấy\s+trang", -10),
    (r"tuyển\s+dụng|việc\s+làm", -8),
    (r"mua\s+bán|khuyến\s+mại|giảm\s+giá", -8),
    (r"đã\s+kết\s+thúc|đã\s+hết\s+hạn|đã\s+bế\s+mạc|đã\s+tổng\s+kết", -9),
    (r"tin\s+tức\s+sự\s+kiện", -3),
]

# Năm cũ -> gần như chắc đã đóng. Tính động theo năm hiện tại.
STALE_YEARS = tuple(str(y) for y in range(CURRENT_YEAR - 7, CURRENT_YEAR))

_UA_OK = re.compile(r"^(https)://", re.I)


# ---------------------------------------------------------------- tìm kiếm
def _unwrap(u: str) -> str:
    """Bóc link redirect (DuckDuckGo uddg / Bing ck-a base64) thành URL thật."""
    if not u:
        return ""
    u = u.replace("&amp;", "&")
    if "duckduckgo.com/l/" in u:
        full = u if u.startswith("http") else "https:" + u
        qs = parse_qs(urlparse(full).query)
        if qs.get("uddg"):
            return qs["uddg"][0]
    m = re.search(r"[?&]u=a1([A-Za-z0-9_\-]+)", u)
    if m:                                    # Bing: u=a1<base64url>
        import base64
        v = m.group(1)
        v += "=" * (-len(v) % 4)
        try:
            real = base64.urlsafe_b64decode(v).decode("utf-8", "replace")
            if real.startswith("http"):
                return real
        except Exception:
            pass
    if u.startswith("//"):
        return "https:" + u
    return u


def _clean_title(t: str) -> str:
    t = re.sub(r"<[^>]+>", "", t or "")
    # entity số: chặn ngoài phạm vi Unicode VÀ chặn surrogate (0xD800-0xDFFF).
    # Surrogate lọt vào sẽ làm json.dumps(...).encode('utf-8') nổi UnicodeEncodeError
    # -> hỏng CẢ lớp AI của lượt quét.
    def _hex(m):
        try:
            v = int(m.group(1), 16)
            if v > 0x10FFFF or 0xD800 <= v <= 0xDFFF:
                return ""
            return chr(v)
        except Exception:
            return ""
    def _dec(m):
        try:
            v = int(m.group(1))
            if v > 0x10FFFF or 0xD800 <= v <= 0xDFFF:
                return ""
            return chr(v)
        except Exception:
            return ""
    t = re.sub(r"&#x([0-9a-fA-F]+);", _hex, t)
    t = re.sub(r"&#(\d+);", _dec, t)
    for a, b in (("&amp;", "&"), ("&quot;", '"'), ("&#x27;", "'"), ("&nbsp;", " "),
                 ("&ensp;", " "), ("&emsp;", " "), ("&thinsp;", " "),
                 ("&copy;", "©"), ("&reg;", "®"), ("&trade;", "™"),
                 ("&laquo;", "«"), ("&raquo;", "»"), ("&ndash;", "–"), ("&mdash;", "—"),
                 ("&hellip;", "…"), ("&lt;", "<"), ("&gt;", ">"), ("&apos;", "'")):
        t = t.replace(a, b)
    return " ".join(t.split())


def _search_bing(s: Session, q: str, limit: int = 10) -> list[dict[str, str]]:
    """Bing — nguồn chính. Trả 200 kèm 10 kết quả/trang, ổn định hơn DDG."""
    url = ("https://www.bing.com/search?q=" + quote(q)
           + "&count=30&cc=vn&setlang=vi")
    c, _, body = s.get(url, timeout=30)
    if c != 200:
        return []
    out, seen = [], set()
    for m in re.finditer(r'<h2><a[^>]*href="([^"]+)"[^>]*>(.*?)</a></h2>', body, re.S):
        real = _unwrap(m.group(1))
        if not real or not _UA_OK.match(real) or _is_blocked(real):
            continue
        p_ = urlparse(real)
        host = p_.netloc.lower()
        if not host or "bing.com" in host or "microsoft.com" in host:
            continue
        # khoá theo host+path+query (KHÔNG chỉ host): 1 portal có thể có nhiều
        # cuộc thi khác kỳ (/thi?k=1, ?k=2) — dedup theo host sẽ nuốt mất
        k_ = f"{host}{p_.path.rstrip('/').lower()}{('?'+p_.query) if p_.query else ''}"
        if k_ in seen:
            continue
        seen.add(k_)
        out.append({"title": _clean_title(m.group(2)), "url": real, "query": q,
                    "via": "bing"})
        if len(out) >= limit:
            break
    return out


def _search_ddg(s: Session, q: str, limit: int = 10) -> list[dict[str, str]]:
    """DuckDuckGo HTML — nguồn dự phòng. Hay bị 202 (chặn tạm) nếu gọi liên tục."""
    url = "https://html.duckduckgo.com/html/?q=" + quote(q)
    c, _, body = s.get(url, timeout=25)
    if c != 200 or "result__a" not in body:
        return []
    out, seen = [], set()
    for m in re.finditer(r'result__a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, re.S):
        real = _unwrap(m.group(1))
        if not real or not _UA_OK.match(real) or _is_blocked(real):
            continue
        p_ = urlparse(real)
        host = p_.netloc.lower()
        if not host:
            continue
        k_ = f"{host}{p_.path.rstrip('/').lower()}{('?'+p_.query) if p_.query else ''}"
        if k_ in seen:
            continue
        seen.add(k_)
        out.append({"title": _clean_title(m.group(2)), "url": real, "query": q,
                    "via": "ddg"})
        if len(out) >= limit:
            break
    return out


def search(s: Session, q: str, limit: int = 10) -> list[dict[str, str]]:
    """Tìm 1 truy vấn: thử Bing trước, DDG sau. Trả [] nếu cả hai đều không được.

    Trả về `[{__err: ...}]` nếu cả 2 nguồn đều lỗi — để tầng trên BIẾT là
    lỗi thật thay vì báo "không có kết quả" (giống nhau, dễ bị nhầm).
    """
    errs = []
    for fn in (_search_bing, _search_ddg):
        try:
            got = fn(s, q, limit)
            if got:
                return got
            errs.append(f"{fn.__name__}: không có kết quả")
        except Exception as e:
            errs.append(f"{fn.__name__}: {type(e).__name__}")
    if errs and all("không có kết quả" not in e for e in errs):
        return [{"__err": "; ".join(errs)[:80]}]
    return []


# ---------------------------------------------------------------- đọc trang
def _text_of(html: str) -> str:
    t = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->", " ",
               html or "", flags=re.S | re.I)
    t = re.sub(r"<[^>]+>", " ", t)
    return _clean_title(t)


def _page_title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.S | re.I)
    if not m:
        return ""
    return _clean_title(m.group(1))


def score_text(text: str, title: str) -> dict[str, Any]:
    """Chấm điểm heuristic. Trả {score, hits, bad, years, ended}."""
    buf = (title + " " + text)[:20000].lower()
    score, hits, bad = 0, [], []
    for pat, pts in POSITIVE:
        if re.search(pat, buf):
            score += pts
            hits.append(pat.replace(r"\s+", " "))
    for pat, pts in NEGATIVE:
        m = re.search(pat, buf)
        if m:
            score += pts
            # lưu TEXT ĐÃ KHỚP (không phải pattern) — cờ `ended` phải dựa vào
            # text thật, không dựa vào chuỗi mẫu (tránh "đã hết hạn đăng ký"
            # bị hiểu nhầm là "cuộc thi đã kết thúc")
            bad.append(m.group(0))
    years = sorted(set(re.findall(r"\b20\d{2}\b", buf)))
    if any(y in STALE_YEARS for y in years) and str(CURRENT_YEAR) not in years:
        score -= 6
        bad.append("chỉ có năm cũ")
    if str(CURRENT_YEAR) in years:
        score += 2
    return {"score": score, "hits": hits, "bad": bad, "years": years,
            "ended": any(re.search(r"đã\s+kết\s+thúc|đã\s+hết\s+hạn|đã\s+bế\s+mạc|đã\s+tổng\s+kết", b)
                        for b in bad)}


def deadline_hint(text: str) -> str:
    """Cố bắt hạn nộp trong text: 'hạn nộp ... 30/12/2026'."""
    m = re.search(r"hạn\s*(?:nộp|dự\s*thi|gửi\s*bài|nhận\s*bài|đăng\s*ký)[^.]{0,60}?"
                  r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text, re.I)
    if not m:
        m = re.search(r"(?:đến|trước|chậm\s*nhất)[^.]{0,40}?"
                      r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text, re.I)
    if not m:
        return ""
    d, mo, y = m.groups()
    raw = f"{y}-{int(mo):02d}-{int(d):02d}T16:59:00Z"
    try:
        from .contests import vn_fmt
        return vn_fmt(raw)
    except Exception:
        return f"{d}/{mo}/{y}"


def _deadline_ts(txt: str) -> float | None:
    """'30/11/2026 23:59' -> epoch. Giờ VIỆT NAM (UTC+7), không phụ thuộc múi giờ máy."""
    import time as _t
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2}))?", (txt or "").strip())
    if not m:
        return None
    d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    hh = int(m.group(4) or 23)
    mm = int(m.group(5) or 59)
    try:
        from datetime import datetime, timedelta, timezone
        vn = timezone(timedelta(hours=7))
        return datetime(y, mo, d, hh, mm, 0, tzinfo=vn).timestamp()
    except Exception:
        try:
            return _t.mktime((y, mo, d, hh, mm, 0, 0, 0, -1))
        except Exception:
            return None


def fetch_info(s: Session, url: str, maxlen: int = 6000) -> dict[str, Any]:
    """Tải 1 trang, trả title + text + điểm."""
    c, final, body = s.get(url, timeout=25)
    if c != 200:
        return {"url": url, "ok": False, "http": c, "title": "", "text": "",
                "score": -99, "reason": f"HTTP {c}"}
    text = _text_of(body)[:maxlen]
    title = _page_title(body)
    sc = score_text(text, title)
    return {"url": url, "final": final, "ok": True, "http": c, "title": title,
            "text": text, "deadline_text": deadline_hint(text), **sc}


# ---------------------------------------------------------------- AI phán
AI_SYSTEM = """Bạn là trợ lý lọc cuộc thi cho một app tự động làm bài trắc nghiệm trực tuyến.
Người dùng cần cuộc thi ĐANG MỞ, làm bài TRÊN WEB, dạng trắc nghiệm (có thể có tự luận),
về pháp luật / an toàn giao thông / bảo hiểm — loại mà app có thể tự động hoá.

Với MỖI mục, trả về đúng 1 dòng JSON, không giải thích ngoài JSON:
{"i":<số thứ tự>,"verdict":"tot"|"co_the"|"khong","ly_do":"<tối đa 16 từ, tiếng Việt>"}

- "tot": rõ ràng là cuộc thi trực tuyến đang mở, phù hợp để thêm vào app
- "co_the": có thể là cuộc thi nhưng thiếu thông tin / chưa rõ còn hạn
- "khong": không phải cuộc thi trực tuyến, đã kết thúc, hoặc không phù hợp

Chỉ dựa vào dữ liệu được cung cấp, KHÔNG bịa."""


def ai_judge(cfg: dict[str, Any], cands: list[dict[str, Any]],
             batch: int = 5) -> dict[int, dict[str, str]]:
    """Nhờ AI phán từng ứng viên. Trả {index: {verdict, ly_do}}.

    Gửi theo LÔ nhỏ: 11 trang trong 1 prompt làm model free timeout / trả thiếu.
    Lô 5 trang: nhanh, và mất 1 lô cũng không mất hết kết quả.
    """
    if not cands:
        return {}
    out: dict[int, dict[str, str]] = {}
    for start in range(0, len(cands), batch):
        chunk = cands[start:start + batch]
        lines = []
        for n, c in enumerate(chunk):
            snippet = (c.get("text") or "")[:420].replace("\n", " ")
            lines.append(f'[{n}] URL: {c["url"]}\n    Tiêu đề: {c.get("title","")[:120]}\n'
                         f'    Trích: {snippet}')
        prompt = ("Dưới đây là các trang tìm được. Phán từng trang:\n\n"
                  + "\n\n".join(lines)
                  + f"\n\nTrả về đúng {len(chunk)} dòng JSON, mỗi dòng 1 mục, theo thứ tự.")
        # bọc TỪNG LÔ: 1 lô lỗi không được làm mất các lô khác
        try:
            raw = ai_complete(prompt, AI_SYSTEM, cfg)
        except Exception:
            continue
        if not isinstance(raw, str) or raw.startswith("ERR"):
            continue
        dec = json.JSONDecoder()
        i = 0
        while i < len(raw):
            while i < len(raw) and raw[i] not in "{":
                i += 1
            if i >= len(raw):
                break
            try:
                obj, end = dec.raw_decode(raw, i)
            except Exception:
                i += 1
                continue
            i = end
            if not isinstance(obj, dict):
                continue
            try:
                idx = int(obj.get("i"))
            except Exception:
                continue
            v = str(obj.get("verdict") or "").strip().lower()
            if v in ("tot", "co_the", "khong") and 0 <= idx < len(chunk):
                out[start + idx] = {"verdict": v, "ly_do": str(obj.get("ly_do") or "")[:120]}
    return out


# ---------------------------------------------------------------- quét
def scan(cfg: dict[str, Any] | None = None, use_ai: bool = True,
         extra_queries: list[str] | None = None,
         only_new: bool = True) -> dict[str, Any]:
    """Quét cuộc thi mới. Trả {ok, found, candidates, skipped, queries, ms}."""
    t0 = time.time()
    s = Session("")                       # IP máy; tìm kiếm công khai, không cần proxy
    queries = list(QUERIES) + list(extra_queries or [])

    hits: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    via_counts: dict[str, int] = {}
    # tìm song song: 6 truy vấn tuần tự mất ~25s
    from concurrent.futures import ThreadPoolExecutor

    def _one_query(q):
        try:
            return q, search(Session(""), q, limit=8)
        except Exception as e:
            return q, [{"__err": type(e).__name__}]

    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(_one_query, queries))

    # khóa theo host+path+query để 2 cuộc thi khác kỳ trên cùng portal
    # vẫn ra 2 ứng viên. Chỉ dùng host để so KNOWN_HOSTS.
    def _k(u: str) -> str:
        p = urlparse(u)
        return f"{p.netloc.lower()}{p.path.rstrip('/').lower()}{('?' + p.query) if p.query else ''}"

    for q, got in results:
        if got and isinstance(got[0], dict) and got[0].get("__err"):
            errors.append(f"{q[:30]}: {got[0]['__err']}")
            continue
        if not got:
            errors.append(f"không có kết quả: {q[:34]}")
            continue
        for h in got:
            if not isinstance(h, dict) or not h.get("url"):
                continue          # entry lạ => h["url"] nổ KeyError, mất cả lượt quét
            via_counts[h.get("via", "?")] = via_counts.get(h.get("via", "?"), 0) + 1
            k = _k(h["url"])
            if k not in hits:
                hits[k] = h

    # only_new=True -> bỏ qua host của 3 cuộc thi đã có (không tải, không chấm)
    # only_new=False -> vẫn tải & chấm, nhưng KHÔNG báo "bỏ qua" (tránh gây nhầm)
    # khoá hits giờ là host+path nên phải lấy netloc từ URL để so KNOWN_HOSTS
    # BẪY: lstrip("www.") cắt theo TẬP KÝ TỰ chứ không phải tiền tố → "web.moi.gov.vn"
    # thành "eb.moi.gov.vn", "www2.x.vn" thành "2.x.vn" → so KNOWN_HOSTS sai,
    # cuộc thi đã có vẫn bị coi là mới.
    def _host_of(u: str) -> str:
        h = urlparse(u).netloc.lower()
        return h[4:] if h.startswith("www.") else h

    skipped = ([h for h in hits.values() if _host_of(h["url"]) in KNOWN_HOSTS]
               if only_new else [])
    fresh = {k: h for k, h in hits.items()
             if _host_of(h["url"]) not in KNOWN_HOSTS or not only_new}

    # đếm theo TỪNG bước để user thấy vì sao "không có gì nghi vấn"
    stages = {
        "searched": len(hits),        # kết quả tìm kiếm (sau khi gộp trùng)
        "fresh": len(fresh),          # còn lại sau khi bỏ host đã có
        "titled": 0,                 # qua bộ lọc tiêu đề
        "fetched": 0,                # tải trang thành công
        "scored": 0,                 # điểm >= 5
    }

    # tải song song — mỗi trang lỗi riêng không được làm hỏng cả lượt quét
    cands: list[dict[str, Any]] = []
    if fresh:
        from concurrent.futures import ThreadPoolExecutor
        # PREFILTER theo TIÊU ĐỀ kết quả tìm kiếm: tiêu đề không hề nhắc tới
        # cuộc thi/thi/pháp luật thì gần như chắc chắn không phải (wikipedia,
        # game online, báo…) → khỏi tải trang, tiết kiệm request + thời gian
        _HINT = re.compile(r"cuộc\s+thi|hội\s+thi|trực\s+tuyến|pháp\s+luật|"
                           r"an\s+toàn\s+giao\s+thông|hiến\s+pháp|dự\s+thi|thể\s+lệ", re.I)
        urls = [v["url"] for v in fresh.values()
                if _HINT.search(v.get("title") or "")]
        stages["titled"] = len(urls)

        def _safe(u):
            # Session riêng cho mỗi URL: cookiejar/opener dùng chung 10 thread
            # là race (cookie trang này ghi đè trang kia) và lỗi bị bỏ im lặng.
            try:
                return fetch_info(Session(""), u)
            except Exception as e:
                return {"url": u, "ok": False, "title": "", "text": "", "score": -99,
                        "reason": f"{type(e).__name__}", "_err": True}

        with ThreadPoolExecutor(max_workers=10) as ex:
            for info in ex.map(_safe, urls):
                if not info.get("ok"):
                    # đếm vào errors để user biết "sao ít trang được xét thế"
                    if info.get("_err"):
                        _h = urlparse(info.get("url") or "").netloc or (info.get("url") or "")
                        errors.append(f"{_h}: {info.get('reason')}")
                    continue
                info["host"] = urlparse(info["url"]).netloc.lower()
                cands.append(info)
                stages["fetched"] += 1

    # bỏ trang rác / bảo trì / đã kết thúc ngay từ heuristic
    keep = []
    for c in cands:
        # đã kết thúc -> loại ngay, không đưa vào keep (nếu không AI lỡ "co_the"
        # hoặc AI không phản hồi thì cuộc thi cũ vẫn lọt vào found)
        if c.get("ended"):
            c["verdict"] = "khong"
            c["ly_do"] = "đã kết thúc"
            c["by"] = "rule"
            continue
        if c["score"] < 5:
            c["verdict"] = "khong"
            c["ly_do"] = "điểm thấp: " + (", ".join(c["bad"][:2]) or "không giống cuộc thi")
            continue
        stages["scored"] += 1
        keep.append(c)

    judged: dict[int, dict[str, str]] = {}
    if use_ai and keep:
        try:
            judged = ai_judge(cfg or {}, keep)
        except Exception as e:
            errors.append("AI: " + type(e).__name__)

    for n, c in enumerate(keep):
        j = judged.get(n)
        if j:
            c["verdict"] = j["verdict"]
            c["ly_do"] = j["ly_do"]
            c["by"] = "ai"
        else:
            c["verdict"] = "co_the" if c["score"] >= 10 else "khong"
            c["ly_do"] = "chấm theo từ khoá (AI không phản hồi)"
            c["by"] = "rule"

    # hạn đã qua -> không "nên thêm" dù AI có chấm tot. deadline_hint có thể
    # bắt nhầm ngày ban hành văn bản, nên đây là chốt chặn cuối.
    now_ts = time.time()
    for c in cands:
        dt = _deadline_ts(c.get("deadline_text"))
        if dt and dt < now_ts and c.get("verdict") in ("tot", "co_the"):
            c["verdict"] = "khong"
            c["ly_do"] = f"hạn đã qua ({c.get('deadline_text')})"
            c["by"] = "rule"

    # gộp: ưu tiên "tot" rồi "co_the", điểm cao trước
    # (giữ từ `cands` để không bỏ sót mục đã gán verdict="khong" ở vòng trên)
    rank = {"tot": 0, "co_the": 1, "khong": 2}
    allc = list(cands)
    allc.sort(key=lambda c: (rank.get(c.get("verdict"), 3), -c.get("score", 0)))

    result = {
        "ok": True,
        "found": len([c for c in allc if c.get("verdict") in ("tot", "co_the")]),
        "total": len(allc),
        "skipped": [{"host": urlparse(x["url"]).netloc, "title": x["title"][:80]}
                    for x in skipped],
        "candidates": [{
            "url": c["url"], "host": c.get("host", ""), "title": c.get("title", "")[:140],
            "verdict": c.get("verdict", ""), "ly_do": c.get("ly_do", ""),
            "by": c.get("by", "rule"), "score": c.get("score", 0),
            "deadline_text": c.get("deadline_text", ""),
            "snippet": (c.get("text") or "")[:260],
            "query": hits.get(_k(c.get("url") or ""), {}).get("query", ""),
        } for c in allc],
        "queries": len(queries),
        "via": via_counts,
        "stages": stages,
        "ms": int((time.time() - t0) * 1000),
        "errors": errors[:5],
        "only_new": only_new,
    }
    return result
