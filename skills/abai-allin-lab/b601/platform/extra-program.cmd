@echo off
rem Started by the capture page for a program in rig\local.yaml extra_programs (b601_web_console.py checks both):
rem B601_EXTRA_SCRIPT is the .py file, B601_EXTRA_ARGS its arguments.
setlocal
chcp 65001 >nul
call "%~dp0_env.cmd" || (pause & exit /b 1)
"%REBOT_PYTHON%" -u "%B601_EXTRA_SCRIPT%" %B601_EXTRA_ARGS%
set "REBOT_EXIT=%ERRORLEVEL%"
echo.
echo Press any key to close this window.
pause >nul
exit /b %REBOT_EXIT%
