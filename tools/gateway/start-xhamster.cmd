@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
:loop
python xhamster_gateway.py --port 8087 --log "%~dp0xhamster-gateway.log"
if errorlevel 100 goto :eof
timeout /t 5 /nobreak >nul
goto loop
