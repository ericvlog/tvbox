param(
    [switch]$DryRun,
    [switch]$Quiet
)

# Kill ONLY the Chrome instances that the TVBox gateways started.
# The user's own Chrome (default profile) is never touched.

$ErrorActionPreference = 'Continue'

$markers = @(
    'sb-gateway-profile',
    'sb-probe-tags',
    'sb-fresh-profile',
    'erome-login-profile',
    'eporner-login-profile',
    'krx18_cap_profile',
    'cj_cap_',
    'HeroeroProfile',
    'heroero-profile'
)

$all = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue
$targets = @()
foreach ($p in $all) {
    $cl = $p.CommandLine
    if (-not $cl) { continue }
    foreach ($m in $markers) {
        if ($cl -like ('*' + $m + '*')) { $targets += $p; break }
    }
}

if ($targets.Count -eq 0) {
    if (-not $Quiet) { 'no gateway Chrome running.' }
    exit 0
}

# only report the browser processes themselves (not every renderer child)
$roots = $targets | Where-Object { $_.CommandLine -notmatch '--type=' }
if (-not $Quiet) {
    'gateway Chrome instances:'
    foreach ($p in $roots) {
        $ud = if ($p.CommandLine -match '--user-data-dir=("[^"]+"|\S+)') { $matches[1].Trim('"') } else { '' }
        '  PID {0,-6} {1}' -f $p.ProcessId, (Split-Path $ud -Leaf)
    }
}

if ($DryRun) { exit 0 }

$killed = 0
foreach ($p in $roots) {
    $r = & taskkill /PID $p.ProcessId /T /F 2>&1
    if ($LASTEXITCODE -eq 0) { $killed++ }
}

Start-Sleep -Milliseconds 700
$left = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $cl = $_.CommandLine; $cl -and ($markers | Where-Object { $cl -like ('*' + $_ + '*') }) })

if (-not $Quiet) {
    'killed {0} browser(s); still alive: {1}' -f $killed, $left.Count
    if ($left.Count -gt 0) { '  (a gateway may have relaunched one - run this again or stop the gateway)' }
}
exit 0
