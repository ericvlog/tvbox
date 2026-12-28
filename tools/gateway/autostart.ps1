param(
    [switch]$On,
    [switch]$Off,
    [switch]$Query
)

# Toggle the "start gateways when Windows boots" entry.
# ON  = put a shortcut to start-all-hidden.vbs into the user's Startup folder
# OFF = remove that shortcut (gateways then start only when you double-click the desktop icon)

$ErrorActionPreference = 'Continue'
$base   = 'C:\Users\plsharevme\tvbox-gateway'
$vbs    = Join-Path $base 'start-all-hidden.vbs'
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'
$lnk     = Join-Path $startup 'TVBox Gateways.lnk'
$backup  = Join-Path $base 'startup-backup'

function Show-State {
    if (Test-Path $lnk) { 'autostart: ON  (TVBox Gateways.lnk in Startup folder)' }
    else { 'autostart: OFF (no Startup entry - start manually from the desktop icon)' }
}

if ($Query) { Show-State; exit 0 }

if ($On) {
    if (-not (Test-Path $vbs)) { "missing: $vbs"; exit 1 }
    $sh = New-Object -ComObject WScript.Shell
    $sc = $sh.CreateShortcut($lnk)
    $sc.TargetPath = 'C:\Windows\System32\wscript.exe'
    $sc.Arguments = '"' + $vbs + '"'
    $sc.WorkingDirectory = $base
    $sc.WindowStyle = 7
    $sc.Description = 'TVBox gateways (8080-8086) on boot'
    $sc.Save()
    Show-State
    exit 0
}

if ($Off) {
    if (Test-Path $lnk) {
        New-Item -ItemType Directory -Force -Path $backup | Out-Null
        Move-Item $lnk (Join-Path $backup 'TVBox Gateways.lnk') -Force
    }
    Show-State
    exit 0
}

Show-State
