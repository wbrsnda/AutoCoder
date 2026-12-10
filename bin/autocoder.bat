@echo off
rem AutoCoder 统一启动器（.bat 别名，兼容只识别 .bat 的老脚本/计划任务）
call "%~dp0autocoder.cmd" %*
exit /b %ERRORLEVEL%
