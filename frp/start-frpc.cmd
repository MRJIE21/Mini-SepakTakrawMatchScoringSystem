@echo off
setlocal
chcp 65001 >nul
set "FRP_LAUNCHER=E:\配置云服务器\Start-ScoringTunnel.ps1"
set "SCORING_PORT=8003"
if "%~1"=="8000" set "SCORING_PORT=8000"
for %%I in ("%~dp0..") do set "PROJECT_DIR=%%~fI"

if not exist "%FRP_LAUNCHER%" (
    echo The ECS tunnel launcher is missing: "%FRP_LAUNCHER%"
    if not defined STSS_FRP_NO_PAUSE pause
    exit /b 1
)

pwsh.exe -NoProfile -File "%FRP_LAUNCHER%" -ProjectPath "%PROJECT_DIR%" -ScoringPort %SCORING_PORT%
set "LAUNCH_STATUS=%ERRORLEVEL%"
if not defined STSS_FRP_NO_PAUSE pause
exit /b %LAUNCH_STATUS%
