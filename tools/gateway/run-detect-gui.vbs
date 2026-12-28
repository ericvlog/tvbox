' TVBox: open the connectivity + gateway control window without any console.
' Called by tvbox-gateway.cmd (double-click desktop icon) and by the menu.
Option Explicit
Dim sh, base
Set sh = CreateObject("WScript.Shell")
base = "C:\Users\plsharevme\tvbox-gateway\"
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & base & "tvbox-detect.ps1"" -Gui -Auto", 0, False