@echo off
chcp 65001 >nul
echo Closing the Chrome instances started by the TVBox gateways ...
echo (your normal Chrome is left alone)
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "C:\Users\plsharevme\tvbox-gateway\clean-chrome.ps1"
echo.
pause