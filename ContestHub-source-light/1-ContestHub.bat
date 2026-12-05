@echo off
setlocal
title ContestHub
cd /d "%~dp0"

rem Python de chay tu nguon. Thu theo thu tu: ban da cai (neu co) -> py launcher
rem -> python tren PATH. May khac khong co Python 3.12 o dung duong dan nay thi
rem van chay duoc, va neu that bai thi in ra LY DO ro rang (khong tat ngay).
set "PY="
set "LOG=%~dp0app.log"

call :find_python
if not defined PY goto :nopython

"%PY%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 (
  echo [LOI] Python qua cu: "%PY%"
  "%PY%" -c "import sys; print('   dang co Python', sys.version.split()[0], '- can 3.11 tro len')"
  echo   Cai Python 3.11+ tu https://www.python.org/downloads/ roi chay lai.
  pause & exit /b 1
)

"%PY%" -c "import webview" >nul 2>&1
if errorlevel 1 (
  echo Dang cai pywebview, cho chut...
  "%PY%" -m pip install --quiet pywebview >> "%LOG%" 2>&1
  rem KIEM TRA LAI sau khi cai: neu van loi thi PHAI bao, khong im lang
  "%PY%" -c "import webview" >nul 2>&1
  if errorlevel 1 (
    echo.
    echo [LOI] Khong cai duoc pywebview.
    echo   1. Kiem tra ket noi mang
    echo   2. Chay tay: "%PY%" -m pip install pywebview
    echo   Chi tiet trong: %LOG%
    echo.
    echo [LOI] pip install pywebview that bai >> "%LOG%"
    pause & exit /b 1
  )
)

rem chay CO console de thay loi ngay (pythonw khong co console nen loi bi nuot)
"%PY%" "%~dp0app_web.py" %*
if errorlevel 1 (
  echo.
  echo [LOI] App thoat voi loi. Chi tiet trong: %LOG%
  pause
  exit /b 1
)
exit /b 0

:find_python
rem 1) Duong dan cai dat quen thuoc (may build) - chi dung neu file that su ton tai
for %%V in (312 313 311 310 39) do (
  if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe" (
    set "PY=%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
  )
)
rem 2) py launcher: tim ban 3.x moi nhat, KHONG phu thuoc duong dan cai dat
if not defined PY (
  py -3 -c "import sys" >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%P in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do set "PY=%%P"
  )
)
rem 3) python tren PATH
if not defined PY (
  for /f "delims=" %%P in ('where python 2^>nul') do if not defined PY set "PY=%%P"
)
exit /b 0

:nopython
echo.
echo [LOI] Khong tim thay Python tren may nay.
echo   ContestHub can Python 3.11 tro len de chay ban nguon.
echo   Tai tai: https://www.python.org/downloads/
echo   Cai xong, MO CUA SO MOI roi chay lai file nay.
echo   (Neu ban chi can dung app: chay ContestHub-Setup.cmd - khong can Python.)
echo.
pause
exit /b 1
