@echo off
setlocal
if "%~1"=="" goto usage
python "%~dp0local_server.py" --database "%~f1"
exit /b %ERRORLEVEL%
:usage
echo Usage: run_app.bat ^<existing-database-path^>
exit /b 2
