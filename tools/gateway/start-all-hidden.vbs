' TVBox local gateways launcher
' 8080 spankbang / 8081 sexkbj / 8082 erome / 8083 cinejoy / 8084 heroero / 8085 fullx / 8086 krx18 / 8087 xhamster / 8088 eporner
' Already-running gateways are skipped (each python exits with code 100 when its port is taken).
Option Explicit
Dim sh, base, repo, fso
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
base = "C:\Users\plsharevme\tvbox-gateway\"
repo = "C:\Users\plsharevme\tvbox-repo"

sh.Run "cmd /c """ & base & "start.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-sexkbj.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-erome.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-heroero.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-cinejoy.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-fullx.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-krx.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-xhamster.cmd""", 0, False
WScript.Sleep 1500
sh.Run "cmd /c """ & base & "start-eporner.cmd""", 0, False

' Wait for every port, then sync this machine IP into the config and push.
Dim i, ready
ready = False
For i = 1 To 40
  WScript.Sleep 3000
  If PortsUp() Then
    ready = True
    Exit For
  End If
Next

If ready And fso.FolderExists(repo & "\.git") Then
  sh.CurrentDirectory = repo
  sh.Run "cmd /c node tools\update-gateway-ip.mjs --push > """ & base & "last-ip-sync.log"" 2>&1", 0, True
End If

Function PortsUp()
  Dim ports, p, ok, http
  ports = Array(8080, 8081, 8082, 8083, 8084, 8085, 8086, 8087, 8088)
  ok = True
  On Error Resume Next
  For Each p In ports
    Set http = CreateObject("MSXML2.ServerXMLHTTP.6.0")
    http.setTimeouts 2000, 2000, 4000, 4000
    http.open "GET", "http://127.0.0.1:" & p & "/", False
    http.send
    If Err.Number <> 0 Or http.Status <> 200 Then ok = False
    Err.Clear
  Next
  On Error Goto 0
  PortsUp = ok
End Function
