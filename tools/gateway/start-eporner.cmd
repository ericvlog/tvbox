@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
:loop
python eporner_gateway.py --port 8088 --log "%~dp0eporner-gateway.log"
if errorlevel 100 exit /b 0
timeout /t 5 /nobreak >nul
goto loop
