"""
ContestHub — tự động trả lời phần trắc nghiệm.

Nguồn đáp án, theo thứ tự tin cậy:
  1. html  — adapter đọc được đáp án đúng ngay trong trang (QDND: biến madapan)
  2. bank  — kho đáp án đã học từ những lần trước (data/answers.json)
  3. ai    — hỏi model, chỉ khi 2 nguồn trên không có

Tự luận KHÔNG bao giờ tự động — UI phải hỏi người dùng trước.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .store import ai_complete, _restrict

import sys as _sys
if getattr(_sys, "frozen", False):
    # chay tu .exe: __file__ nam trong _MEIPASS (thu muc TAM, doi moi lan chay)
    # => kho dap an ghi vao do roi bi xoa khi thoat, .exe khong bao gio hoc duoc.
    BANK_FILE = Path(_sys.executable).resolve().parent / "data" / "answers.json"
else:
    BANK_FILE = Path(__file__).resolve().parent.parent / "data" / "answers.json"
_ORIG_BANK = BANK_FILE


def _bank_path() -> Path:
    """Kho đáp án tính tại LÚC DÙNG theo store.DATA_DIR.

    BANK_FILE đóng băng lúc import là cùng một lỗi như store.ACC_FILE: test
    trên bản sao vẫn đọc/ghi data/answers.json THẬT. Gán đè trực tiếp (test)
    vẫn thắng.
    """
    if BANK_FILE != _ORIG_BANK:
        return BANK_FILE
    from . import store as _store
    return _store.DATA_DIR / "answers.json"
_bank_lock = threading.RLock()


# ---------------------------------------------------------------- kho đáp án
def qhash(text: str, options: list[dict]) -> str:
    """Băm theo NỘI DUNG, không theo thứ tự phương án (đề đảo thứ tự mỗi lượt)."""
    stem = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    # options có thể là list[str] nếu adapter/JS gửi sai shape => o.get() nổ
    # AttributeError, cả vòng giải chết. ponytail: coi phần tử lạ là rỗng.
    opts = sorted(re.sub(r"\s+", " ", str(o.get("text") or "")).strip().lower()
                  if isinstance(o, dict) else str(o or "").strip().lower()
                  for o in options or [])
    raw = stem + "||" + "|".join(opts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _quarantine() -> None:
    """Đổi tên file kho hỏng. Nuốt lỗi: file đang bị process khác giữ thì
    rename ném PermissionError — trước đây ném thẳng ra khỏi bank_size().

    Bản .corrupt CŨ được XOAY VÒNG (.corrupt.json.1, .2, …) — không được đè,
    lần hỏng sau sẽ xoá mất bản hỏng trước (có thể là bản user cứu được)."""
    try:
        p = _bank_path()
        target = p.with_suffix(".corrupt.json")
        n = 1
        while target.exists() and n < 10:
            target = p.with_suffix(f".corrupt.{n}.json")
            n += 1
        p.replace(target)
    except OSError:
        pass


class BankUnreadable(Exception):
    """answers.json đang bị giữ / không đọc được (PermissionError, là thư mục…).

    KHÁC với file HỎNG: không quarantine (đổi tên file đang bị process khác giữ
    sẽ hỏng dữ liệu của process đó) và KHÔNG ghi đè — chỉ coi như kho rỗng.
    """


class BankCorrupt(Exception):
    """answers.json HỎNG thật (JSON không parse) — đã cách ly giữ lại bytes.

    Ghi đè file này = XOÁ sạch các câu đã học trước đó. Caller phải DỪNG.
    """


def _load_raw() -> Any:
    p = _bank_path()
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        # File HỎNG thật. Cách ly (giữ bytes cho user) rồi BÁO — caller
        # phải biết là đã mất kho, không được coi như kho rỗng rồi ghi đè.
        _quarantine()
        raise BankCorrupt("answers.json hỏng — đã cách ly giữ lại bản cứu")
    except OSError as e:
        # ĐỌC lỗi ≠ file HỎNG (giống store._read_json): answers.json đang bị
        # process khác giữ, hoặc là THƯ MỤC, hoặc ổ đĩa lỗi. Trước đây
        # PermissionError nổi ra khỏi bank_get ⇒ auto.solve chết ⇒ app trả 0
        # đáp án dù AI vẫn trả lời được.
        raise BankUnreadable(str(e)) from e


def _load() -> dict:
    # Quarantine và đọc phải cùng lock với ghi; tránh rename bản vừa học.
    with _bank_lock:
        try:
            data = _load_raw()
        except BankUnreadable:
            # file đang bị process khác giữ / là thư mục ⇒ coi như kho RỖNG,
            # nhưng KHÔNG quarantine (đổi tên file của process khác = hỏng dữ
            # liệu của họ) và KHÔNG ghi đè.
            return {}
        except BankCorrupt:
            # File hỏng thật ⇒ đã cách ly giữ lại bytes. Trả rỗng cho LỚT ĐỌC
            # (app vẫn chạy), nhưng bank_put sẽ DỪNG (xem bank_put).
            return {}
        if not isinstance(data, dict):
            # JSON hợp lệ nhưng sai schema vẫn là dữ liệu cần giữ lại trước ghi.
            _quarantine()
            return {}
        return data


def _save(data: dict) -> None:
    """Ghi ATOMIC dưới lock; process crash trước replace giữ nguyên file cũ."""
    from .store import _replace_with_retry
    with _bank_lock:
        p = _bank_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        # Tên .tmp phải theo PID: 2 bản ContestHub cùng trỏ 1 data/ dùng
        # chung "answers.tmp" ⇒ process B replace trước, process A gặp
        # FileNotFoundError ⇒ mất lần lưu.
        tmp = p.with_suffix(p.suffix + f".{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=1))
                f.flush()
                os.fsync(f.fileno())
            _restrict(tmp)          # answers.json cũng nằm trong data/ ⇒ khoá quyền đọc
            _replace_with_retry(tmp, p)
            # .bak = bản TỐT MỚI NHẤT (mirror), không phải bản "trước đó".
            # Kho đáp án chỉ GHI THÊM ⇒ mirror là toàn bộ kho; file chính bị hỏng
            # (user sửa tay / ghi dở) thì .bak cứu được MỌI câu đã học.
            try:
                bak = p.with_suffix(p.suffix + ".bak")
                shutil.copy2(p, bak)
            except Exception:
                pass
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise


def bank_get(h: str, contest: str = "") -> str:
    """Lấy đáp án đã học. Có `contest` thì CHỈ nhận bản ghi cùng cuộc thi —
    cùng câu hỏi ở 2 cuộc thi khác nhau có thể khác đáp án; không kiểm tra
    thì kho nhiễm chéo và tự tô sai."""
    with _bank_lock:
        rec = _load().get(h) or {}
    # bản ghi sửa tay thành "abc" (string) => rec.get nổ AttributeError
    if not isinstance(rec, dict):
        return ""
    if contest and rec.get("contest") and rec["contest"] != contest:
        return ""
    return str(rec.get("answer_text") or "")


def bank_put(h: str, answer_text: str, contest: str = "") -> None:
    """Lưu theo NGUYÊN VĂN text của phương án đúng — A/B/C/D đổi thứ tự nên không lưu nhãn."""
    if not h or not answer_text:
        return
    with _bank_lock:
        try:
            data = _load_raw()
        except BankUnreadable:
            # KHÔNG ĐỌC ĐƯỢC ⇒ KHÔNG GHI. Ghi `{}` + 1 câu mới sẽ XOÁ mất các
            # câu đã học của process đang giữ file.
            return
        except BankCorrupt:
            # File HỎNG thật, đã cách ly giữ lại bytes. Ghi đè lúc này =
            # XOÁ sạch các câu đã học. Thử cứu từ .bak (mirror lần ghi tốt
            # gần nhất) — nếu không có .bak thì DỪNG, không ghi.
            from .store import _json_ok
            p = _bank_path()
            bak = p.with_suffix(p.suffix + ".bak")
            if not _json_ok(bak, dict):
                return
            try:
                data = json.loads(bak.read_text(encoding="utf-8"))
            except Exception:
                return
        if not isinstance(data, dict):
            # Kho HỎNG (JSON sai schema). Khôi phục từ .bak nếu còn; không có
            # ⇒ DỪNG, không ghi đè (bản hỏng đã giữ ở *.corrupt.json).
            from .store import _json_ok
            p = _bank_path()
            bak = p.with_suffix(p.suffix + ".bak")
            if not _json_ok(bak, dict):
                return
            try:
                data = json.loads(bak.read_text(encoding="utf-8"))
            except Exception:
                return
            if not isinstance(data, dict):
                return
        old = data.get(h)
        if isinstance(old, dict) and old.get("answer_text") == answer_text:
            return
        data[h] = {"answer_text": answer_text, "contest": contest}
        _save(data)


def bank_size() -> int:
    with _bank_lock:
        return len(_load())


# ---------------------------------------------------------------- chọn đáp án
def _pick_by_text(options: list[dict], answer_text: str) -> str:
    """Khớp nguyên văn (đã chuẩn hoá) → trả key A/B/C/D. Không khớp thì ''."""
    want = re.sub(r"\s+", " ", (answer_text or "")).strip().lower()
    if not want:
        return ""
    norm = [(o.get("key") or "", re.sub(r"\s+", " ", (o.get("text") or "")).strip().lower())
            for o in options]
    for k, t in norm:
        if t == want:
            return k
    # khớp lỏng: một bên chứa bên kia (AI hay cắt bớt dấu câu).
    # CHỈ nhận khi có ĐÚNG 1 ứng viên khớp — nếu nhiều (vd 'Phải giảm tốc độ'
    # là chuỗi con của 'Phải giảm tốc độ và nhường đường') thì phải chọn cái
    # DÀI NHẤT, không lấy cái đầu tiên theo thứ tự A/B/C/D.
    hits = [(k, t) for k, t in norm if t and (t in want or want in t)]
    if len(hits) == 1:
        return hits[0][0]
    if hits:
        best = max(hits, key=lambda kt: len(kt[1]))
        # chỉ nhận khi bản dài nhất phủ gần hết đáp án mong muốn
        if len(best[1]) >= len(want) * 0.8 or len(want) >= len(best[1]) * 0.8:
            return best[0]
    return ""


def _ai_answer(contest_name: str, q: dict, idx: int, total: int, cfg: dict) -> str:
    """Hỏi AI 1 câu, trả key. Sai/không rõ thì ''."""
    opts = q.get("options") or []
    opts = [o for o in opts if isinstance(o, dict)]
    lines = "\n".join(f"{o.get('key')}. {o.get('text')}" for o in opts)
    prompt = (
        f"Đây là câu {idx + 1}/{total} trong bài thi trắc nghiệm pháp luật Việt Nam "
        f"({contest_name}).\n\nCâu hỏi: {q.get('text')}\n\n{lines}\n\n"
        "Chọn đúng MỘT phương án. Trả lời CHỈ bằng một chữ cái trong "
        f"{''.join(str(o.get('key') or '') for o in opts)}. Không giải thích."
    )
    out = ai_complete(prompt, "Bạn là chuyên gia pháp luật Việt Nam, trả lời chính xác và ngắn gọn.", cfg)
    if out.startswith("ERR"):
        return ""
    m = re.match(r"^\s*([A-H])", out.strip().upper())
    if m and m.group(1) in [o.get("key") for o in opts]:
        return m.group(1)
    return ""


def solve(contest_key: str, contest_name: str, questions: list[dict],
          cfg: dict, use_ai: bool = True, progress=None) -> dict:
    """
    questions: [{id, text, options:[{key,text,id}], correctKey?, media?}]
    Trả {answers: {qid: key}, sources: {qid: 'html'|'bank'|'ai'|''}, stats, needs_media: [qid]}
    Câu có `media` (hình/video) mà AI không trả lời được → ghi vào needs_media để UI báo.
    """
    answers: dict[str, str] = {}
    sources: dict[str, str] = {}
    needs_media: list[str] = []
    total = len(questions)

    # ---- vòng 1: giải bằng HTML + kho (không tốn mạng)
    todo: list[tuple[int, dict, str]] = []
    for i, q in enumerate(questions):
        if not isinstance(q, dict):
            continue                       # entry hỏng không được làm chết cả lượt
        qid = str(q.get("id"))
        opts = [o for o in (q.get("options") or []) if isinstance(o, dict)]
        key, src = "", ""

        ck = str(q.get("correctKey") or "").strip().upper()
        if ck and any(o.get("key") == ck for o in opts):
            key, src = ck, "html"
        else:
            # TRA KHO BANG KEY CUOC THI ("qdnd"), KHONG PHAI TEN HIEN THI.
            # learn() ghi rec["contest"] = key cua tai khoan (app_web.py) nen tra
            # bang ten se LUON lech => kho dap an chet, moi luot lai goi AI.
            ans_text = bank_get(qhash(q.get("text", ""), opts), contest_key)
            # CHỈ dùng kho khi khớp được ĐÚNG 1 phương án. Trước đây khớp lỏng
            # kiểu "chứa chuỗi" nên tô sai mà vẫn gắn nhãn 'bank' (user tin là
            # đáp án đã học) và lần sau learn() còn ghi đáp án sai vào kho.
            if ans_text:
                hits = [o for o in opts
                        if re.sub(r"\s+", " ", (o.get("text") or "")).strip().lower()
                        == re.sub(r"\s+", " ", ans_text).strip().lower()]
                k2 = hits[0].get("key") if len(hits) == 1 else ""
                if k2:
                    key, src = k2, "bank"

        if key:
            answers[qid] = key
            sources[qid] = src
        elif q.get("media"):
            # CÂU CÓ HÌNH/VIDEO: KHÔNG đưa cho AI. Prompt chỉ có chữ, AI không
            # thấy ảnh nên đoán mù mà vẫn trả đáp án ⇒ tô sai mà user tin.
            # Để TRỐNG + báo người xem hình rồi tự chọn.
            needs_media.append(qid)
        else:
            todo.append((i, q, qid))

    # ---- vòng 2: AI, chạy SONG SONG (tuần tự 5 câu từng mất ~150s)
    if use_ai and todo:
        if progress:
            progress(f"AI đang trả lời {len(todo)} câu…")

        def work(item):
            i, q, qid = item
            try:
                return qid, _ai_answer(contest_name, q, i, total, cfg)
            except Exception:
                return qid, ""

        workers = min(5, len(todo))
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for qid, k in ex.map(work, todo):
                if k:
                    answers[qid] = k
                    sources[qid] = "ai"

    # ---- còn trống + có hình → cần người xem (đã bắt ở vòng 1; giữ đây để
    # an toàn nếu todo được nạp từ đường khác)
    for i, q, qid in todo:
        if qid not in answers and q.get("media") and qid not in needs_media:
            needs_media.append(qid)

    stats = {
        "total": total,
        "solved": len(answers),
        "html": sum(1 for v in sources.values() if v == "html"),
        "bank": sum(1 for v in sources.values() if v == "bank"),
        "ai": sum(1 for v in sources.values() if v == "ai"),
        "unsolved": total - len(answers),
    }
    return {"answers": answers, "sources": sources, "stats": stats,
            # `keys` = đáp án app ĐỀ XUẤT cho từng câu. `answers` là đáp án
            # CUỐI CÙNG (user có thể sửa tay). Nộp bài phải so 2 cái này để chỉ
            # học khi user nộp đúng đề xuất — nếu không sẽ học lựa chọn tay của
            # user (có thể sai) với nhãn "chắc chắn".
            "keys": dict(answers), "needs_media": needs_media}


def learn(questions: list[dict], answers: dict[str, str], contest: str,
          sources: dict[str, str] | None = None,
          expected_keys: dict[str, str] | None = None) -> int:
    """Sau khi nộp: lưu đáp án user đã chọn vào kho (chuẩn theo nguyên văn).

    `answers[qid]` có thể là CHỮ CÁI ('A') hoặc NGUYÊN VĂN phương án
    (ATGT gửi {optionId, text}) → so cả 2.

    `sources[qid]` cho biết đáp án đó từ đâu: 'html' (đề nhúng sẵn đáp án),
    'bank' (đã học từ lần trước) hay 'ai' (AI đoán). **CHỈ học nguồn 'html'/'bank'.**
    Đáp án AI đoán có thể sai; học vào kho là đoán mù — lần sau app tô sai
    và gắn nhãn 'đã học' ⇒ người dùng tin là đáp án chuẩn.
    """
    n = 0
    sources = {str(k): v for k, v in (sources or {}).items()}
    expected_keys = {str(k): v for k, v in (expected_keys or {}).items()}
    answers = {str(k): v for k, v in (answers or {}).items()}
    for q in questions:
        if not isinstance(q, dict):
            continue
        qid = str(q.get("id"))
        # CHỈ học khi có nhãn nguồn CHẮC CHẮN. Trước đây `sources is None` được
        # hiểu là "tin hết" (default-allow) ⇒ gọi learn() thiếu sources là học
        # luôn đáp án AI đoán. Giờ không có nhãn = không học.
        src = ((sources or {}).get(qid) or "").lower()
        if src not in ("html", "bank"):
            continue
        key = answers.get(qid)
        if not key:
            continue
        opts = [o for o in (q.get("options") or []) if isinstance(o, dict)]
        opt = next((o for o in opts if o.get("key") == key), None)
        if opt is None:
            # ATGT gửi NGUYÊN VĂN phương án (app đề xuất thì là CHỮ CÁI).
            # Ưu tiên khớp NGUYÊN VĂN; khớp lỏng chỉ là dự phòng — khớp lỏng
            # có thể chọn nhầm phương án ⇒ học nhầm đáp án sai vào kho.
            opt = next((o for o in opts if (o.get("text") or "") == key), None)
        if opt is None:
            # Khớp lỏng chỉ dành cho TEXT dài (ATGT). Giá trị 1 ký tự ("A") dễ
            # dính vào phương án khác (vd text "Cả A và B.") ⇒ học nhầm vào kho.
            if len(str(key)) > 1:
                k2 = _pick_by_text(opts, key)
                opt = next((o for o in opts if o.get("key") == k2), None) if k2 else None
        if opt is None:
            continue
        # So "user có sửa tay không" bằng KEY phương án, KHÔNG bằng giá trị raw:
        # raw của ATGT là TEXT còn expected là CHỮ CÁI → so text với chữ cái
        # luôn lệch ⇒ ATGT học được 0 câu mà không báo lỗi (kho đáp án chết).
        expect = (expected_keys or {}).get(qid)
        if expect and str(opt.get("key")) != str(expect):
            continue
        bank_put(qhash(q.get("text", ""), opts), opt.get("text", ""), contest)
        n += 1
    return n
