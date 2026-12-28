param(
  [switch]$Ips,
  [switch]$Status,
  [switch]$Stop,
  [int]$Wait = 0
)

$ErrorActionPreference = 'SilentlyContinue'
$ports = 8080, 8081, 8082, 8083, 8084, 8085, 8086, 8087, 8088

function Show-Ips {
  Write-Host '[1/3] 检查当前本机 IP ...'
  $ips = Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
    $_.IPAddress -notmatch '^(127\.|169\.254\.)'
  } | Sort-Object InterfaceAlias
  if (-not $ips) { Write-Host '      (没有非回环 IPv4)' -ForegroundColor Yellow; return }
  foreach ($a in $ips) { Write-Host ('      {0,-16} {1}' -f $a.IPAddress, $a.InterfaceAlias) }
}

function Test-Port([int]$p) {
  try {
    $r = Invoke-WebRequest ("http://127.0.0.1:{0}/api.php/provide/vod/?ac=list&pg=1" -f $p) -UseBasicParsing -TimeoutSec 45
    $j = $r.Content | ConvertFrom-Json
    return @{ ok = $true; count = $j.list.Count; cls = ($j.class | ForEach-Object { $_.type_name }) -join ',' }
  } catch {
    $null = $?
    try { $r2 = Invoke-WebRequest ("http://127.0.0.1:{0}/" -f $p) -UseBasicParsing -TimeoutSec 10; if ($r2.StatusCode -eq 200) { return @{ ok = $true; count = -1; cls = '' } } } catch { $null = $? }
    return @{ ok = $false; count = 0; cls = '' }
  }
}

function Wait-Ports([int]$secs) {
  $deadline = (Get-Date).AddSeconds($secs)
  do {
    $alive = 0
    foreach ($p in $ports) { if ((Test-Port $p).ok) { $alive++ } }
    if ($alive -ge $ports.Count) { return $true }
    Start-Sleep -Seconds 3
  } while ((Get-Date) -lt $deadline)
  return $false
}

function Show-Status {
  Write-Host '---------------- 状态 ----------------'
  foreach ($p in $ports) {
    $r = Test-Port $p
    if ($r.ok) {
      if ($r.count -ge 0) { Write-Host ('   {0}  OK   {1} 条   class={2}' -f $p, $r.count, $r.cls) }
      else { Write-Host ('   {0}  OK   (无列表接口)' -f $p) }
    } else {
      Write-Host ('   {0}  不可用' -f $p) -ForegroundColor Yellow
    }
  }
}

function Test-TcpLocal([int]$p) {
  $c = New-Object System.Net.Sockets.TcpClient
  try { $iar = $c.BeginConnect('127.0.0.1', $p, $null, $null); if ($iar.AsyncWaitHandle.WaitOne(300)) { $c.EndConnect($iar); return $true }; return $false } catch { return $false } finally { try { $c.Close() } catch { } }
}

function Stop-All {
  Write-Host '正在停止（先杀 cmd 外壳，否则会被 :loop 重生）...'
  try { Get-CimInstance Win32_Process -Filter "Name='wscript.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -match 'start-all-hidden\.vbs' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue } } catch { }
  try {
    Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" -ErrorAction SilentlyContinue | Where-Object {
      $_.CommandLine -and ($_.CommandLine -match 'tvbox-gateway\\start[^\\]*\.cmd' -or $_.CommandLine -match 'start-erome|start-sexkbj|start-xhamster|start-eporner')
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  } catch { }
  Start-Sleep -Milliseconds 800
  try {
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue | Where-Object {
      $_.CommandLine -and ($_.CommandLine -match '_gateway\.py' -or $_.CommandLine -match 'sbgateway\.py')
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
  } catch { }
  $markers = 'sb-gateway-profile|sb-probe-tags|sb-fresh-profile|erome-login-profile|eporner-login-profile|krx18_cap_profile|cj_cap_|HeroeroProfile|heroero-profile'
  try {
    Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue | Where-Object {
      $_.CommandLine -and ($_.CommandLine -match '--user-data-dir=.*(' + $markers + ')') -and ($_.CommandLine -notmatch '--type=')
    } | ForEach-Object { & taskkill /PID $_.ProcessId /T /F 2>&1 | Out-Null }
  } catch { }
  Start-Sleep -Milliseconds 1200
  $left = 0
  foreach ($p in $ports) { if (Test-TcpLocal $p) { $left++ } }
  if ($left -eq 0) { Write-Host '      [OK] 全部网关已关闭' -ForegroundColor Green } else { Write-Host ('      [!] 还有 {0} 个端口在监听' -f $left) -ForegroundColor Yellow }
  Show-Status
}

if ($Ips) { Show-Ips; exit 0 }
if ($Stop) { Stop-All; exit 0 }
if ($Wait -gt 0) { if (Wait-Ports $Wait) { Write-Host '      [OK] 全部 9 个端口都在应答'; exit 0 } else { Write-Host '      [!] 有端口没应答' -ForegroundColor Yellow; exit 1 } }
Show-Status
