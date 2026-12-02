@echo off
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
:loop
python "%~dp0krx18_gateway.py" --port 8086 --log "%~dp0krx18-gateway.log"
if errorlevel 100 goto :eof
timeout /t 5 /nobreak >nul
goto loop
