@echo off
setlocal
chcp 65001 >nul
call "%~dp0_env.cmd" || (pause & exit /b 1)
"%REBOT_PYTHON%" -u "%~dp0b601_rollout.py" --dry-run
set "REBOT_EXIT=%ERRORLEVEL%"
echo.
echo Press any key to close this window.
pause >nul
exit /b %REBOT_EXIT%
