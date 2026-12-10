@echo off
rem AutoCoder Web 客户端启动器 —— 传统 cmd.exe / Windows 控制台
rem 环境变量：PORT（默认 8000）、HOST（默认 0.0.0.0）、AUTOCODER_HOME
setlocal EnableExtensions

set "SCRIPT_DIR=%~dp0"
for %%I in ("%SCRIPT_DIR%..") do set "ROOT=%%~fI"
if not defined AUTOCODER_HOME set "AUTOCODER_HOME=%ROOT%"

set "PYTHONUTF8=1"
if not defined PYTHONIOENCODING set "PYTHONIOENCODING=utf-8:replace"

if exist "%ROOT%\.venv\Scripts\python.exe" (
    set "PY=%ROOT%\.venv\Scripts\python.exe"
) else if exist "%ROOT%\.venv\bin\python.exe" (
    set "PY=%ROOT%\.venv\bin\python.exe"
) else (
    set "PY=python"
)

set "BUILD=1"
set "RELOAD="
:parse
if "%~1"=="" goto run
if "%~1"=="--no-build" set "BUILD=0"
if "%~1"=="--reload" set "RELOAD=--reload"
shift
goto parse

:run
pushd "%ROOT%"
if "%BUILD%"=="1" if exist "%ROOT%\client\web\package.json" (
    echo Building frontend...
    pushd "%ROOT%\client\web"
    call npm run build
    popd
)

if not defined PORT set "PORT=8000"
if not defined HOST set "HOST=0.0.0.0"

echo AutoCoder Web: http://localhost:%PORT%
"%PY%" -m uvicorn client.server.app:app --host %HOST% --port %PORT% %RELOAD%
popd
endlocal
