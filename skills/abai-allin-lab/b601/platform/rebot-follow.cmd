@echo off
setlocal
chcp 65001 >nul
call "%~dp0_env.cmd" || (pause & exit /b 1)

if /i "%~1"=="--check" goto check
"%REBOT_PYTHON%" -u "%~dp0rebot_follow.py"
set "REBOT_EXIT=%ERRORLEVEL%"
echo.
echo Press any key to close this window.
pause >nul
exit /b %REBOT_EXIT%

:check
"%REBOT_PYTHON%" -u "%~dp0rebot_follow.py" --check
exit /b %ERRORLEVEL%
