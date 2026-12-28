@echo off
chcp 65001 >nul
set PYTHONUTF8=1
set BASE=C:\Users\plsharevme\tvbox-gateway
set REPO=C:\Users\plsharevme\tvbox-repo
set PS=powershell -NoProfile -ExecutionPolicy Bypass -File "%BASE%\status.ps1"
cd /d "%BASE%"

if /i "%~1"=="menu" goto menu
if /i "%~1"=="stop" goto stoponly
if /i "%~1"=="status" goto statusonly
if /i "%~1"=="ip" goto iponly
if /i "%~1"=="detect" goto detectonly
if /i "%~1"=="detectgui" goto detectgui
goto auto

:auto
rem Double-click flow: no launcher dialog any more.
rem Open the "TVBox connection check" window directly; it keeps gateways running,
rem starts any missing gateway in the background, and carries all old launcher buttons.
start "" wscript.exe "%BASE%\run-detect-gui.vbs"
exit /b 0

:detect_short
start "" wscript.exe "%BASE%\run-detect-gui.vbs"
exit /b 0

:detectonly
if not "%~2"=="" (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%BASE%\tvbox-detect.ps1" -BoxIp "%~2"
) else (
  powershell -NoProfile -ExecutionPolicy Bypass -File "%BASE%\tvbox-detect.ps1"
)
exit /b %ERRORLEVEL%

:detectgui
start "" wscript.exe "%BASE%\run-detect-gui.vbs"
exit /b 0

:menu
cls
echo ==========================================
echo   TVBox local gateways
echo ==========================================
echo.
%PS% -Status
echo.
echo   [1] start all  (background, no window)
echo   [2] stop all
echo   [3] restart all
echo   [4] re-sync local IP and push
echo   [5] status only
echo   [6] open log folder
echo   [7] close the gateway Chrome instances (your own Chrome stays)
echo   [8] detect TVBox box + gateway reachability (GUI window with gateway control)
echo   [0] exit
echo.
set /p CH=select: 
if "%CH%"=="1" goto start
if "%CH%"=="2" goto stop
if "%CH%"=="3" goto restart
if "%CH%"=="4" goto ip
if "%CH%"=="5" goto status
if "%CH%"=="6" goto logs
if "%CH%"=="7" goto cleanchrome
if "%CH%"=="8" goto detectgui
if "%CH%"=="0" exit /b 0
goto menu

:start
echo starting all gateways in background ...
wscript "%BASE%\start-all-hidden.vbs"
ping -n 13 127.0.0.1 >nul
goto status

:restart
%PS% -Stop
wscript "%BASE%\start-all-hidden.vbs"
ping -n 13 127.0.0.1 >nul
goto status

:stop
:stoponly
%PS% -Stop
if /i "%~1"=="stop" exit /b 0
goto menu

:statusonly
%PS% -Status
exit /b 0

:status
echo.
%PS% -Status
echo.
pause
goto menu

:ip
:iponly
pushd "%REPO%"
node tools\update-gateway-ip.mjs --push
popd
if /i "%~1"=="ip" exit /b 0
echo.
pause
goto menu

:logs
start "" "%BASE%"
goto menu

:cleanchrome
powershell -NoProfile -ExecutionPolicy Bypass -File "%BASE%\clean-chrome.ps1"
echo.
pause
goto menu