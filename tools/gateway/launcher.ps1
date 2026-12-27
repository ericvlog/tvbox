param(
    [switch]$Detect
)

# TVBox gateway launcher prompt.
# Exit codes (consumed by tvbox-gateway.cmd):
#   10 = keep running (do nothing)
#   11 = stop all
#   12 = restart all
#   13 = nothing was running (caller starts fresh)
#   20 = cancelled (do nothing)

$ErrorActionPreference = 'Continue'
$SW = [Diagnostics.Stopwatch]::StartNew()
function Mark($m){ Write-Log ('{0}ms {1}' -f $SW.ElapsedMilliseconds, $m) }
$BASE = 'C:\Users\plsharevme\tvbox-gateway'
$LOG  = Join-Path $BASE 'launcher.log'

$names = @{
    8080 = 'spankbang'
    8081 = 'sexkbj'
    8082 = 'erome'
    8083 = 'cinejoy'
    8084 = 'heroero'
    8085 = 'fullx'
    8086 = 'krx18'
    8087 = 'xhamster'
    8088 = 'eporner'
}

function Test-Port([int]$p) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect('127.0.0.1', $p, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(300)) { $c.EndConnect($iar); return $true }
        return $false
    } catch { return $false } finally { try { $c.Close() } catch { } }
}

function Get-UpPorts {
    $up = New-Object System.Collections.ArrayList
    foreach ($p in ($names.Keys | Sort-Object)) {
        if (Test-Port $p) { [void]$up.Add($p) }
    }
    return $up
}
function Write-Log($text) {
    try {
        $line = ('{0}  {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $text)
        Add-Content -Path $LOG -Value $line -Encoding UTF8
    } catch { }
}

$up = Get-UpPorts
Mark ('ports detected: ' + ($up -join ','))

if ($Detect) {
    $list = @($up | ForEach-Object { [pscustomobject]@{ port = $_; name = $names[$_] } })
    $list | ConvertTo-Json -Compress
    exit 0
}

if ($up.Count -eq 0) {
    Write-Log 'no gateway running -> start fresh (13)'
    exit 13
}

$running = ($up | ForEach-Object { '{0} {1}' -f $_, $names[$_] }) -join '  |  '

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$form = New-Object System.Windows.Forms.Form
$form.Text = 'TVBox 网关 - 已在运行'
$form.Size = New-Object System.Drawing.Size(520, 260)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.TopMost = $true
$form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9)

$head = New-Object System.Windows.Forms.Label
$head.Text = '网关已经在后台运行：'
$head.Location = New-Object System.Drawing.Point(18, 16)
$head.AutoSize = $true
$form.Controls.Add($head)

$lblList = New-Object System.Windows.Forms.Label
$lblList.Text = $running
$lblList.Location = New-Object System.Drawing.Point(18, 42)
$lblList.Size = New-Object System.Drawing.Size(470, 46)
$form.Controls.Add($lblList)

$ask = New-Object System.Windows.Forms.Label
$ask.Text = '要怎么办？'
$ask.Location = New-Object System.Drawing.Point(18, 92)
$ask.AutoSize = $true
$form.Controls.Add($ask)

$btnKeep = New-Object System.Windows.Forms.Button
$btnKeep.Text = '继续运行'
$btnKeep.Location = New-Object System.Drawing.Point(18, 130)
$btnKeep.Size = New-Object System.Drawing.Size(110, 34)
$form.Controls.Add($btnKeep)

$btnRestart = New-Object System.Windows.Forms.Button
$btnRestart.Text = '重启全部'
$btnRestart.Location = New-Object System.Drawing.Point(138, 130)
$btnRestart.Size = New-Object System.Drawing.Size(110, 34)
$form.Controls.Add($btnRestart)

$btnStop = New-Object System.Windows.Forms.Button
$btnStop.Text = '关闭全部进程'
$btnStop.Location = New-Object System.Drawing.Point(258, 130)
$btnStop.Size = New-Object System.Drawing.Size(120, 34)
$form.Controls.Add($btnStop)

$btnCancel = New-Object System.Windows.Forms.Button
$btnCancel.Text = '取消'
$btnCancel.Location = New-Object System.Drawing.Point(388, 130)
$btnCancel.Size = New-Object System.Drawing.Size(90, 34)
$form.Controls.Add($btnCancel)

$hint = New-Object System.Windows.Forms.Label
$hint.Text = '继续运行 = 什么都不做，直接关掉这个窗口；重启全部 = 先杀进程再重新拉起并同步 IP。'
$hint.Location = New-Object System.Drawing.Point(18, 176)
$hint.Size = New-Object System.Drawing.Size(470, 40)
$hint.ForeColor = [System.Drawing.Color]::DimGray
$form.Controls.Add($hint)

$script:choice = 20

$btnKeep.Add_Click({ $script:choice = 10; $form.Close() })
$btnRestart.Add_Click({ $script:choice = 12; $form.Close() })
$btnStop.Add_Click({ $script:choice = 11; $form.Close() })
$btnCancel.Add_Click({ $script:choice = 20; $form.Close() })

$form.AcceptButton = $btnKeep
$form.CancelButton = $btnCancel
$form.Add_Shown({ $form.Activate(); Mark 'dialog shown' })

[void]$form.ShowDialog()

Write-Log ('running: ' + $running + ' -> choice ' + $script:choice)
exit $script:choice
