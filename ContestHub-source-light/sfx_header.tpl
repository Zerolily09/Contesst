@echo off
setlocal enableextensions
title ContestHub - cai dat
set "APP=%USERPROFILE%\ContestHub"
set "OFF=@OFF@"
REM APPQ = %APP% voi dau nhay don nhan doi, de dua vao chuoi '...' cua PowerShell
set "APPQ=%APP%"
set "APPQ=%APPQ:'=''%"

echo.
echo     Dang cai / cap nhat ContestHub vao may ...
echo.

set "TMPZ=%TEMP%\ch%RANDOM%.zip"
REM Duong dan co dau nhay don (C:\Users\D'Angelo) lam vo chuoi '...' cua PowerShell.
REM Nhan doi dau nhay cho MOI duong dan dua vao PowerShell ben duoi.
set "MEQ=%~f0"
set "MEQ=%MEQ:'=''%"
set "TMPQ=%TMPZ%"
set "TMPQ=%TMPQ:'=''%"
powershell -NoProfile -Command "$fs=[IO.File]::OpenRead('%MEQ%'); $null=$fs.Seek([int64]%OFF%,'Begin'); $fo=[IO.File]::Create('%TMPQ%'); $fs.CopyTo($fo); $fo.Dispose(); $fs.Dispose()"
if not exist "%TMPZ%" goto :pse

REM Giai nen vao thu muc TAM roi chi GHI DE file app - KHONG xoa thu muc data\
REM (data\ chua tai khoan + mat khau; xoa o do = mat tai khoan cua nguoi dung).
REM Chay lai file .cmd de CAP NHAT - khong con chi mo ban cu.
set "STAGE=%TEMP%\chstage%RANDOM%"
set "STQ=%STAGE%"
set "STQ=%STQ:'=''%"
powershell -NoProfile -Command "New-Item -ItemType Directory -Force -Path '%STQ%' | Out-Null; Add-Type -Assembly 'System.IO.Compression.FileSystem'; [IO.Compression.ZipFile]::ExtractToDirectory('%TMPQ%','%STQ%')"
del /q "%TMPZ%" >nul 2>&1
if not exist "%STAGE%\ContestHub.exe" goto :unzip

if not exist "%APP%" mkdir "%APP%" >nul 2>&1

REM Neu app dang mo thi KHONG the ghi de .exe. Truoc day cmd van in "Xong"
REM va mo lai .exe CU => nguoi dung tuong da cap nhat.
REM Dung PowerShell (khong dung tasklist|find) vi find.exe co the bi PATH khac
REM chiem (git-bash/MSYS) => guard im lang khong chay.
REM Chi chan khi process ContestHub dang chay TU CHINH thu muc %APP%: ban cai o
REM thu muc khac (hoac ban portable) khong giu file cua ta, chan no la vo ly.
powershell -NoProfile -Command "if (Get-Process ContestHub -ErrorAction SilentlyContinue | Where-Object { $p=$null; try { $p=$_.Path } catch {} ; $p -and ([IO.Path]::GetDirectoryName($p) -eq '%APPQ%') }) { exit 1 } else { exit 0 }"
if errorlevel 1 (
  echo.
  echo     [!] ContestHub dang MO. Hay TAT app roi chay lai file nay.
  echo     Khong cap nhat duoc khi app dang chay - tranh hong file.
  pause
  exit /b 1
)

set "STGQ=%STAGE%"
set "STGQ=%STGQ:'=''%"
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; Copy-Item -Path '%STGQ%\*' -Destination '%APPQ%' -Recurse -Force"
if errorlevel 1 goto :copyfail
if exist "%STAGE%" rd /s /q "%STAGE%" >nul 2>&1

if not exist "%APP%\ContestHub.exe" goto :unzip
echo.
echo     Xong. Du lieu cua ban (tai khoan) duoc giu nguyen trong "%APP%\data"
echo     Dang mo ContestHub...
start "" "%APP%\ContestHub.exe"
powershell -NoProfile -Command "Start-Sleep -Seconds 2"
exit /b 0

:copyfail
echo.
echo     [X] CAP NHAT THAT BAI - khong ghi duoc file vao:
echo         %APP%
echo     Thuong do app dang chay hoac thieu quyen ghi.
echo     Hay TAT ContestHub roi chay lai file nay. Du lieu cua ban KHONG bi mat.
if exist "%STAGE%" rd /s /q "%STAGE%" >nul 2>&1
pause
exit /b 1

:pse
where powershell >nul 2>&1
if errorlevel 1 (
  echo [LOI] Khong giai nen duoc: may thieu PowerShell.
  pause
  exit /b 1
)
echo [LOI] Khong giai nen duoc file cai dat.
echo   Duong dan chua ky tu PowerShell khong hiep ^(vi du dau nhay don^).
echo   Hay chuyen file nay vao thu muc khac tren o dia ^(vi du D:\^) roi chay lai.
pause
exit /b 1

:unzip
echo [LOI] Giai nen loi. Thu chay lai bang quyen Administrator.
if exist "%STAGE%" rd /s /q "%STAGE%" >nul 2>&1
pause
exit /b 1
