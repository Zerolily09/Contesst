# -*- coding: utf-8 -*-
"""Build ContestHub -> 1 file .exe (PyInstaller onefile).

Chạy:  python build_exe.py
Kết quả: dist/ContestHub.exe

THỨ TỰ: build_exe.py TRƯỚC, build_cmd.py SAU. build_cmd.py từ chối đóng gói
một .exe cũ hơn nguồn (exe bên trong .cmd không khớp bản đã test).

Lưu ý: data/ KHÔNG nhúng vào exe — dữ liệu người dùng nằm cạnh exe (portable),
để bản mới không ghi đè tài khoản/mật khẩu đã lưu.
"""
import hashlib
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SEP = ";"  # Windows
EXE = ROOT / "dist" / "ContestHub.exe"
CMD_OUT = ROOT / "ContestHub-Setup.cmd"


def stale_exe(root) -> list:
    """Nguồn mới hơn .exe -> bản build đang cũ (app sẽ chạy code cũ đã test)."""
    root = Path(root)
    exe = root / "dist" / "ContestHub.exe"
    if not exe.is_file():
        return []
    t = exe.stat().st_mtime
    files = [root / "app_web.py", *sorted((root / "core").glob("*.py"))]
    files += [p for p in sorted((root / "ui").rglob("*"))
              if p.is_file() and "__pycache__" not in p.parts]
    return [p.relative_to(root).as_posix() for p in files
            if p.is_file() and p.stat().st_mtime > t]


def src_modules(root) -> list:
    """Module python cua app (app_web + core/*.py) — phai co trong exe."""
    root = Path(root)
    out = ["app_web"]
    for p in sorted((root / "core").rglob("*.py")):
        if "__pycache__" in p.parts:
            continue
        rel = p.relative_to(root).with_suffix("")
        mod = ".".join(rel.parts)
        out.append(mod[:-9] if mod.endswith(".__init__") else mod)
    return out


def code_fingerprint(code) -> tuple:
    """Fingerprint bytecode — so sanh exe voi nguon, KHONG phu thuoc mtime.

    Giu ca bang thong tin dong (co_lnotab) vi source sua chi comment/docstring
    cung phai bat build lai: app chay code khac nguon thi test sai ban.
    """
    consts = []
    for c in code.co_consts:
        if isinstance(c, type(code)):
            consts.append(("C", code_fingerprint(c)))
        else:
            consts.append((type(c).__name__, c))
    try:
        lines = tuple(code.co_lines())      # bang dong (3.10+); co_lnotab deprecated
    except Exception:
        lines = ()
    return (code.co_code, code.co_names, code.co_varnames, code.co_freevars,
            code.co_cellvars, code.co_flags, code.co_argcount,
            code.co_kwonlyargcount, code.co_posonlyargcount, code.co_nlocals,
            code.co_stacksize, code.co_firstlineno, lines,
            getattr(code, "co_exceptiontable", b""), tuple(consts))

def code_matches_source(exe: str, root) -> list:
    """Module python trong exe khac nguon ⇒ exe la ban cu (dung mtime de lua?).

    Tra ve danh sach module lech. Khong doc duoc ⇒ [] (khong chan build).
    """
    import marshal
    import tempfile
    try:
        from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    except ImportError:
        return []
    root = Path(root)
    try:
        r = CArchiveReader(exe)
    except Exception:
        return []
    # Build bang Python khac interpreter => bytecode khong so sanh duoc
    # (moi version doi opcode). Kiem tra DLL python trong exe truoc.
    dll = next((k for k in r.toc if re.match(r"python\d+\.dll$", k, re.I)), None)
    if dll:
        m = re.search(r"python(\d)(\d+)\.dll$", dll, re.I)
        if m and (int(m.group(1)), int(m.group(2))) != sys.version_info[:2]:
            return []            # build bang Python khac — bo qua, khong bao loi
    mods = {}
    pyz = next((k for k in r.toc if k.lower().split(".")[-1] == "pyz"), None)
    if pyz:
        fd, tmp = tempfile.mkstemp(suffix=".pyz")
        os.close(fd)
        try:
            with open(tmp, "wb") as f:
                f.write(r.extract(pyz))
            z = ZlibArchiveReader(tmp)
            for m in z.toc:
                try:
                    mods[m] = z.extract(m)
                except Exception:
                    pass
        finally:
            os.remove(tmp)
    for m in ("app_web",):
        try:
            mods[m] = marshal.loads(r.extract(m))
        except Exception:
            pass
    bad = []
    for mod in src_modules(root):
        path = root / (mod.replace(".", "/") + ".py")
        if not path.is_file():
            continue
        emb = mods.get(mod)
        if emb is None or not hasattr(emb, "co_code"):
            bad.append(mod)       # module khong co trong exe
            continue
        try:
            fresh = compile(path.read_text(encoding="utf-8"), emb.co_filename, "exec")
        except SyntaxError:
            continue
        if code_fingerprint(emb) != code_fingerprint(fresh):
            bad.append(mod)
    return bad


def main() -> int:
    # Thu vien ma app import o CAP MODULE: thieu 1 cai la exe build ra van chay
    # duoc luc build nhung CHET ngay khi mo (windowed = khong console, khong thay
    # gi). Bao loi o day thay vi ship mot exe chet.
    for mod in ("webview", "socks", "sockshandler"):
        try:
            __import__(mod)
        except Exception as e:
            print(f"[LOI] thieu {mod} ({e}) — pip install {mod if mod != 'socks' else 'PySocks'}")
            return 1
    old = stale_exe(ROOT)     # canh bao TRUOC khi build: ban .exe dang nam trong
    if old:                   # dist/ chay code cu, ai test bang no la test sai ban
        print(f"[!] .exe cu hon {len(old)} file nguon (vd {old[0]}) — build nay se sua")
    # ui/ là NGUỒN SỰ THẬT: --add-data đóng gói CẢ thư mục nên file mới thêm
    # vào ui/ tự được đưa vào exe. Hardcode danh sách file ở đây = thêm
    # ui/js/xyz.js mà quên khai báo ⇒ exe thiếu file ⇒ app chết lúc mở.
    ui_dir = ROOT / "ui"
    ui_files = [p for p in sorted(ui_dir.rglob("*"))
                if p.is_file() and "__pycache__" not in p.parts]
    if not ui_files or not (ui_dir / "index.html").is_file():
        print("[LOI] ui/ rong hoac thieu index.html — app se mo ra roi tat")
        return 1
    args = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile",
        "--name", "ContestHub",
        # .spec là ĐẦU RA của PyInstaller (chứa đường dẫn tuyệt đối, ghi đè mỗi
        # lần build) — để trong build/ thay vì đè ContestHub.spec ở gốc repo,
        # nơi có người tưởng nó là nguồn và chạy `pyinstaller ContestHub.spec`
        # ⇒ build từ spec cũ (data/ui của lần trước).
        "--specpath", str(ROOT / "build" / "spec"),
        "--windowed",                      # không hiện console đen
        # UI nhúng vào exe
        "--add-data", f"{ROOT / 'ui'}{SEP}ui",
        # pywebview cần các hidden import này khi đóng gói
        "--hidden-import", "webview",
        "--hidden-import", "webview.platforms.edgechromium",
        "--hidden-import", "webview.platforms.mshtml",
        "--hidden-import", "clr",
        "--collect-all", "webview",
        "--collect-all", "socks",
        "--collect-all", "sockshandler",
        str(ROOT / "app_web.py"),
    ]
    print(" ".join(args[:4]), "...")
    r = subprocess.run(args, cwd=str(ROOT))
    if r.returncode != 0:
        print("[LOI] PyInstaller that bai")
        return r.returncode

    if not EXE.exists():
        print("[LOI] khong thay dist/ContestHub.exe")
        return 1
    # KIEM TRA exe vua build: ui/ phai nam TRONG _MEIPASS (app_web. RES_DIR),
    # DUNG BYTE so voi ui/ tren dia, va data/ (config.json + accounts.json) khong lot vao.
    try:
        from PyInstaller.archive.readers import CArchiveReader
        r = CArchiveReader(str(EXE))
        names = [k.replace("\\", "/") for k in r.toc]
        # DANH SACH ui/ LAY TU CAY TREN DIA (khong hardcode) ⇒ file ui moi
        # them sau nay cung duoc kiem tra, khong lan thuong.
        want = {"ui/" + p.relative_to(ui_dir).as_posix() for p in ui_files}
        gap = sorted(w for w in want if w not in names)
        diff = [n for n in names if n.startswith("ui/")
                and hashlib.sha256(r.extract(n.replace("/", "\\"))).hexdigest()
                != hashlib.sha256((ROOT / n).read_bytes()).hexdigest()]
        leak = [n for n in names if n.startswith(("data/", "build/"))]
        # Module python cua app phai co trong exe (PYZ hoac CArchive) — thieu
        # 1 module = app chet luc chay nhung ban chay tu nguon thi binh thuong.
        mods = set(names)
        pyz = next((k for k in r.toc if k.lower().split(".")[-1] == "pyz"), None)
        if pyz:
            import tempfile
            fd, tmp = tempfile.mkstemp(suffix=".pyz")
            os.close(fd)
            with open(tmp, "wb") as f:
                f.write(r.extract(pyz))
            try:
                from PyInstaller.archive.readers import ZlibArchiveReader
                mods |= set(ZlibArchiveReader(tmp).toc)
            finally:
                os.remove(tmp)
        miss_mod = [m for m in src_modules(ROOT) if m not in mods]
        # CODE trong exe phai khop nguon — mtime khong du (copy de giu mtime,
        # sua file roi checkout lai cũng giu mtime) ⇒ doi byte thay doi mtime.
        diff_code = code_matches_source(str(EXE), ROOT)
        if gap or diff or leak or miss_mod or diff_code:
            print(f"[LOI] exe sai noi dung: thieu={gap or 'khong'} | "
                  f"ui khac dia={diff or 'khong'} | lot={leak or 'khong'} | "
                  f"thieu module={miss_mod or 'khong'} | "
                  f"code khac nguon={diff_code or 'khong'}")
            return 1
    except ImportError:
        print("[!] khong kiem tra duoc noi dung exe (thieu PyInstaller)")
    print(f"[OK] {EXE}  ({EXE.stat().st_size / 1024 / 1024:.1f} MB)")
    # Nguon bi sua TRONG luc PyInstaller chay -> exe la ban nua voi, khong build lai
    # duoc (nguoi khac dang sua). Phai bao, khong duoc coi la ban da test.
    during = stale_exe(ROOT)
    if during:
        print(f"[LOI] nguon bi sua trong luc build: {', '.join(during[:5])} "
              f"(+{max(0, len(during) - 5)}) — chay lai build_exe.py khi sua xong")
        return 1
    if CMD_OUT.is_file() and CMD_OUT.stat().st_mtime < EXE.stat().st_mtime:
        print("[!] ContestHub-Setup.cmd CU hon .exe — chay tiep: python build_cmd.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
