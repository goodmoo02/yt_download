@echo off
rem 더블클릭하면 GUI 실행. 처음 한 번은 아래 줄로 yt-dlp와 Deno(유튜브 JS 해독용) 설치/업데이트:
rem   py -3.13 -m pip install -U "yt-dlp[default]" deno
cd /d "%~dp0"
start "" pyw -3.13 yt_downloader.py
