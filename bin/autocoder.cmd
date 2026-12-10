@echo off
rem AutoCoder 统一启动器 —— 传统 cmd.exe / Windows 控制台
rem 用法：把 bin\ 加入 PATH，之后在任意目录执行 `autocoder` 即可唤起交互。
rem 不做 chcp 65001（避免污染用户控制台代码页），改用 PYTHONUTF8 让 Python
rem 侧统一使用 UTF-8；传统控制台如需纯 ASCII 可 set AUTOCODER_ASCII=1。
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

pushd "%ROOT%"
"%PY%" -m autocoder.cli %*
set "EXITCODE=%ERRORLEVEL%"
popd

endlocal & exit /b %EXITCODE%
