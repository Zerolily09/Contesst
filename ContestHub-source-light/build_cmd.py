#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""build_cmd.py — đóng ContestHub thành 1 file .cmd tự cài.

Layout: [header .bat padded tới OFF bytes] + [zip payload]

THỨ TỰ BẮT BUỘC: python build_exe.py  RỒI  python build_cmd.py.
Script này TỪ CHỐI đóng gói khi dist/ContestHub.exe cũ hơn app_web.py / core/ / ui/
(vì .cmd sẽ nhúng bản .exe cũ mà người dùng tưởng là bản vừa build).

Một nguồn sự thật: payload CHỈ chứa ContestHub.exe. `ui/` đã nhúng trong .exe
(PyInstaller --add-data) và là bản app thật sự đọc lúc chạy (`RES_DIR` = _MEIPASS
trong app_web.py), nên bản `ui/` ngoài trước đây là bản thứ hai KHÔNG ai đọc —
chính chỗ có thể lệch với bản trong exe. Bỏ nó: không còn gì để lệch.

data/ KHÔNG BAO GIỜ nhúng (chứa config.json + accounts.json thật).
"""
import hashlib
import os
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
OFF = 4096
sys.path.insert(0, HERE)

# File tai lieu di kem installer. DANH SACH NAY LA NGUON SU SUAT DUY NHAT —
# them file moi vao day (khong sua o cho nao khac).
INCLUDE_FILES = ("HUONG-DAN.txt",)
# File do build_cmd.py TỰ SINH trong payload — không cần khai báo
GENERATED_FILES = ("README-CAI-DAT.txt",)


def extra_docs() -> list:
    """File .txt o goc repo CHUA nam trong payload ⇒ bi bo qua khi dong goi.

    Khong tu dong them (se lan nuoc ngoai) — bao loi, nguoi dung tu quyet dinh.
    Chi canh file van phong (chu hoa + dau gach) — file .txt sinh ra lúc build
    (log, output) khong phai tai lieu nen bo qua.
    """
    out = []
    for f in sorted(os.listdir(HERE)):
        if not f.lower().endswith(".txt") or f in INCLUDE_FILES or f in GENERATED_FILES:
            continue
        if not os.path.isfile(os.path.join(HERE, f)):
            continue
        stem = f[:-4]
        if not stem or not stem[0].isupper():
            continue                      # log/output cua build
        out.append(f)
    return out

# Thứ không bao giờ được vào payload: dữ liệu người dùng
FORBIDDEN = ("data/", "build/", "__pycache__/")


def header(off: int) -> bytes:
    tpl = open(os.path.join(HERE, "sfx_header.tpl"), encoding="utf-8").read()
    # cmd.exe doc .bat theo code page OEM cua may (437/1258/…), nen ky tu >127 se
    # hien thanh rac tren may khac (dau dai U+2014 -> "â€”"). Encode ASCII STRICT:
    # build bao loi ngay thay vi lang le ship installer doc khong duoc.
    txt = tpl.replace("@OFF@", str(off))     # do dai doi ⇒ bao loi tren txt, khong phai tpl
    try:
        b = txt.encode("ascii")
    except UnicodeEncodeError as e:
        line = txt[:e.start].count("\n") + 1
        raise SystemExit(
            f"[LOI] sfx_header.tpl dong {line}: ky tu ngoai ASCII "
            f"{txt[e.start]!r} (U+{ord(txt[e.start]):04X}) - doi sang ASCII")
    if b"\r\n" not in b[:40]:
        b = b.replace(b"\n", b"\r\n")          # batch cần CRLF
    b += b"\r\n"
    if len(b) > off:
        raise SystemExit(f"header dài {len(b)} > {off} — tăng OFF")
    return b + b"\x00" * (off - len(b))


def sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for blk in iter(lambda: f.read(1 << 20), b""):
            h.update(blk)
    return h.hexdigest()


def embedded_ui(exe: str):
    """{rel: sha256} của ui/ nằm TRONG .exe — bản app thật sự đọc lúc chạy."""
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except Exception:
        return None                       # không đọc được -> chỉ cảnh báo
    r = CArchiveReader(exe)
    return {k.replace("\\", "/"): hashlib.sha256(r.extract(k)).hexdigest()
            for k in r.toc if k.replace("\\", "/").startswith("ui/")}


def build(out_path: str) -> None:
    src_exe = os.path.join(HERE, "dist", "ContestHub.exe")
    if not os.path.exists(src_exe):
        raise SystemExit(f"không thấy {src_exe} — chạy build_exe.py trước")

    from build_exe import stale_exe
    stale = stale_exe(HERE)
    if stale:
        raise SystemExit(
            "[LOI] dist/ContestHub.exe CU hon nguon: " + ", ".join(stale[:6]) +
            f" (+{max(0, len(stale) - 6)})\n"
            "      Chay lai: python build_exe.py   roi   python build_cmd.py")
    # CODE trong .exe phai khop nguon — mtime khong du (sua file roi copy de
    # giu mtime la qua duoc). .cmd chua exe cu = nguoi dung chay ban cu.
    from build_exe import code_matches_source
    bad_code = code_matches_source(src_exe, HERE)
    if bad_code:
        raise SystemExit(
            "[LOI] code trong .exe KHAC nguon: " + ", ".join(bad_code[:6]) +
            f" (+{max(0, len(bad_code) - 6)})\n"
            "      Chay lai: python build_exe.py   roi   python build_cmd.py")

    items = [(src_exe, "ContestHub.exe")]
    inc = INCLUDE_FILES
    gone_src = [f for f in inc if not os.path.exists(os.path.join(HERE, f))]
    if gone_src:
        raise SystemExit(f"[LOI] thieu file nguon de dong goi: {', '.join(gone_src)}")
    items += [(os.path.join(HERE, f), f) for f in inc]
    for _, rel in items:
        if rel.startswith(FORBIDDEN):
            raise SystemExit(f"[LOI] payload chua {rel} — data/ la du lieu nguoi dung")
    # File .txt o goc repo CHUA vao payload ⇒ bi bo qua khi ngan dung goi.
    extra = extra_docs()
    if extra:
        raise SystemExit(
            "[LOI] file .txt o goc repo CHUA duoc dong goi: " + ", ".join(extra) +
            "\n      Them vao INCLUDE_FILES trong build_cmd.py (dong 30) roi chay lai")

    # ui/ chỉ có MỘT bản: bên trong .exe. So NỘI DUNG, không chỉ tên: file sửa
    # xong bị copy đè ngược mtime (hoặc giữ mtime) vẫn lọt cửa mtime ở build_exe.
    inner = embedded_ui(src_exe)
    if inner is not None:
        have = {os.path.relpath(os.path.join(r, f), HERE).replace("\\", "/"): full
                for r, ds, fs in os.walk(os.path.join(HERE, "ui"))
                if "__pycache__" not in r for f in fs
                for full in [os.path.join(r, f)]}
        diff = sorted(rel for rel, full in have.items()
                      if inner.get(rel) != sha_file(full))
        gone = sorted(set(inner) - set(have))
        if not inner or diff or gone:
            raise SystemExit(
                "[LOI] ui/ trong .exe khac nguon: " + ", ".join(diff or gone or ["<khong co ui/>"]) +
                "\n      Chay lai: python build_exe.py")

    fd, tmp = tempfile.mkstemp(suffix=".zip")   # tên riêng: 2 build song song không đè nhau
    os.close(fd)
    part = out_path + ".part"     # ghi xong mới replace: crash giữa chừng không để lại .cmd hỏng
    n = 0
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for full, rel in items:
                z.write(full, rel)
                n += 1
            z.writestr("README-CAI-DAT.txt",
                       "Double-click ContestHub.exe de chay.\r\n"
                       "Du lieu (tai khoan, cau hinh) nam trong thu muc data\\ canh file exe.\r\n"
                       "Cap nhat ban moi: chay lai file .cmd cai dat (du lieu GIU NGUYEN).\r\n"
                       "\r\n"
                       "KHONG copy thu muc data/ sang may nguoi khac neu chua doi mat khau.\r\n")
            n += 1

        with open(part, "wb") as o:
            o.write(header(OFF))
            with open(tmp, "rb") as p:
                for blk in iter(lambda: p.read(1 << 20), b""):
                    o.write(blk)
        os.replace(part, out_path)
    finally:
        for f in (tmp, part):
            if os.path.exists(f):
                os.remove(f)

    size = os.path.getsize(out_path) / 1e6
    print(f"OFF={OFF} | {n} file -> {out_path} ({size:.1f} MB)")

    # VERIFY: .exe trong payload phải byte-identical với dist/ — đây là chỗ đã
    # từng lệch (payload chứa .exe của lần build trước).
    zf = zipfile.ZipFile(out_path)
    names = set(zf.namelist())
    missing = sorted(rel for _, rel in items if rel not in names)
    junk = sorted(x for x in names if x.startswith(FORBIDDEN))
    same = hashlib.sha256(zf.read("ContestHub.exe")).hexdigest() == sha_file(src_exe)
    print(f"   {n} file | thieu={missing or 'khong'} | data/={junk or 'khong'}"
          f" | exe giong dist={same}")
    if missing or junk or not same:
        raise SystemExit("[LOI] payload sai — khong ship file nay")
    print("[OK] payload đầy đủ")


if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        HERE, "ContestHub-Setup.cmd")
    build(out)
