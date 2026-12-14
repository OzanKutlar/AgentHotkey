@echo off
setlocal
set "REPO_DIR=%~dp0"
if "%REPO_DIR:~-1%"=="\" set "REPO_DIR=%REPO_DIR:~0,-1%"
set "LIB_DIR=%USERPROFILE%\Documents\AutoHotkey\Lib"

if not exist "%LIB_DIR%" (
    mkdir "%LIB_DIR%"
    if errorlevel 1 (
        echo [AgentHotkey] Failed to create %LIB_DIR%
        pause
        exit /b 1
    )
)

copy /Y "%REPO_DIR%\ahk\Agent.ahk" "%LIB_DIR%\Agent.ahk" >nul
if errorlevel 1 (
    echo [AgentHotkey] Failed to copy Agent.ahk to %LIB_DIR%
    pause
    exit /b 1
)

(
    echo [AgentHotkey]
    echo repo_dir=%REPO_DIR%
) > "%LIB_DIR%\AgentHotkey.ini"

echo [AgentHotkey] Installed successfully!
echo   Library : %LIB_DIR%\Agent.ahk
echo   Config  : %LIB_DIR%\AgentHotkey.ini
echo.
echo Any AutoHotkey v1.1 script can now call Agent("...") without #Include.
pause
