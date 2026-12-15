@echo off
setlocal
title YT 다운로더 설치
cd /d "%~dp0"
echo YT 다운로더 설치를 시작합니다.
echo.

rem ---- 파이썬 3.10 이상 + tkinter 찾기 (없으면 winget 으로 Python 3.13 설치)
set PY=
py -3.13 -c "import tkinter" >nul 2>&1 && set PY=py -3.13
if not defined PY py -3 -c "import sys,tkinter;sys.exit(sys.version_info<(3,10))" >nul 2>&1 && set PY=py -3
if not defined PY python -c "import sys,tkinter;sys.exit(sys.version_info<(3,10))" >nul 2>&1 && set PY=python
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY goto have_python

echo 파이썬이 없어 Python 3.13 을 설치합니다. (1~3분)
winget --version >nul 2>&1
if errorlevel 1 goto no_winget
winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if defined PY goto have_python

:no_winget
echo.
echo 파이썬을 자동으로 설치하지 못했습니다.
echo 열리는 페이지에서 Python 3.13 을 받아 설치한 뒤 이 파일을 다시 실행하세요.
echo (설치 첫 화면에서 "Add python.exe to PATH" 를 체크하세요)
start "" https://www.python.org/downloads/windows/
pause
exit /b 1

:have_python
echo 파이썬: %PY%
%PY% "%~dp0setup_app.py"
if errorlevel 1 (
  echo.
  echo 설치 중 문제가 생겼습니다. 위 메시지를 확인하세요.
)
echo.
pause
