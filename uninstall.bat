@echo off
title YT 다운로더 제거
echo 브라우저에서 다운로더 등록을 해제합니다.
reg delete "HKCU\Software\BraveSoftware\Brave-Browser\NativeMessagingHosts\com.ytdl.host" /f >nul 2>&1
reg delete "HKCU\Software\Google\Chrome\NativeMessagingHosts\com.ytdl.host" /f >nul 2>&1
reg delete "HKCU\Software\Microsoft\Edge\NativeMessagingHosts\com.ytdl.host" /f >nul 2>&1
del /q "%~dp0ytdl_host.bat" "%~dp0ytdl_host.json" >nul 2>&1
echo.
echo 완료. 남은 정리:
echo   1) 브라우저 확장 프로그램 페이지에서 'YT 다운로더'를 삭제하세요.
echo   2) 이 폴더(%~dp0)를 지우면 프로그램이 모두 지워집니다.
echo      받은 영상과 DB(저장 폴더의 downloads.db)는 지워지지 않습니다.
echo.
pause
