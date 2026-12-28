param(
    [switch]$Gui,
    [switch]$Auto,
    [string]$BoxIp = ''
)

# TVBox connectivity auto-detection.
# Text mode (default): prints a coloured report to the console.
# -Gui: WinForms window showing the same report with gateway control buttons (start / restart /
#       stop all / keep running / sync IP / logs / clean gateway Chrome) + Re-detect / Copy / Close.
# -Auto: (with -Gui) start hidden gateways if not all 9 are up, then detect; no launcher dialog.
#
# What it checks:
#   1. local gateway ports 8080-8088 (TCP + GET / JSON site name)
#   2. TVBox box over ADB (existing device, saved IP, or neighbour scan :5555)
#      -> model / FongMi version / running state / IP / subscription URL (shared_prefs)
#   3. subscription URL fetched on PC -> HTTP code + which LAN IPs the config points to
#   4. box -> gateway requests executed ON the box through toybox nc (HTTP 200 per port)

$ErrorActionPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$BASE     = 'C:\Users\plsharevme\tvbox-gateway'
$ADB      = 'C:\adb\adb.exe'
$BOX_FILE = Join-Path $BASE 'tvbox-box.txt'
$names = [ordered]@{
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

function New-Line($kind, $text) { return [pscustomobject]@{ kind = $kind; text = [string]$text } }

function Test-Tcp([string]$ip, [int]$port, [int]$ms = 400) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $iar = $c.BeginConnect($ip, $port, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne($ms)) { $c.EndConnect($iar); return $true }
        return $false
    } catch { return $false } finally { try { $c.Close() } catch { } }
}

function Get-PcIps {
    $defIdx = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue | ForEach-Object { $_.InterfaceIndex })
    $all = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' })
    $list = @()
    foreach ($a in $all) {
        $list += [pscustomobject]@{
            ip           = $a.IPAddress
            alias        = [string]$a.InterfaceAlias
            index        = $a.InterfaceIndex
            prefix       = $a.PrefixLength
            defaultRoute = ($defIdx -contains $a.InterfaceIndex)
        }
    }
    return @($list | Sort-Object @{Expression = { -not $_.defaultRoute }}, @{Expression = { $_.index }})
}

function Get-HttpRoot([string]$ip, [int]$port, [int]$timeoutMs = 1500) {
    try {
        $req = [System.Net.HttpWebRequest]::Create(('http://{0}:{1}/' -f $ip, $port))
        $req.Timeout = $timeoutMs
        $req.ReadWriteTimeout = $timeoutMs
        $req.AllowAutoRedirect = $false
        $req.UserAgent = 'tvbox-detect'
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $sr = New-Object System.IO.StreamReader($resp.GetResponseStream())
        $body = $sr.ReadToEnd()
        $sr.Close(); $resp.Close()
        $site = ''
        try { $site = [string](($body | ConvertFrom-Json).site) } catch { }
        return [pscustomobject]@{ code = $code; site = $site }
    } catch {
        $r = $_.Exception.Response
        if ($r) { try { return [pscustomobject]@{ code = [int]$r.StatusCode; site = '' } } catch { } }
        return [pscustomobject]@{ code = 0; site = '' }
    }
}

function Get-SubscriptionInfo([string]$url) {
    $res = @{ url = $url; code = 0; ips = @() }
    if (-not $url) { return [pscustomobject]$res }
    try {
        $req = [System.Net.HttpWebRequest]::Create($url)
        $req.Timeout = 9000
        $req.ReadWriteTimeout = 9000
        $req.AllowAutoRedirect = $true
        $req.UserAgent = 'Mozilla/5.0'
        $resp = $req.GetResponse()
        $res.code = [int]$resp.StatusCode
        $sr = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
        $body = $sr.ReadToEnd()
        $sr.Close(); $resp.Close()
        if ($res.code -eq 200 -and $body.Length -gt 200) {
            $ms = [regex]::Matches($body, 'http://((?:\d{1,3}\.){3}\d{1,3}):(\d{2,5})')
            $set = @{}
            foreach ($m in $ms) { $set[($m.Groups[1].Value + ':' + $m.Groups[2].Value)] = $true }
            $res.ips = @($set.Keys | Sort-Object)
        }
    } catch {
        $r = $_.Exception.Response
        if ($r) { try { $res.code = [int]$r.StatusCode } catch { } }
    }
    return [pscustomobject]$res
}

function Get-AdbDevices {
    if (-not (Test-Path $ADB)) { return @() }
    $out = @(& $ADB devices 2>$null)
    $list = @()
    foreach ($line in $out) {
        if ("$line" -match '^(\S+)\s+device\b') { $list += $Matches[1] }
    }
    return $list
}

function Get-NeighbourIPs {
    $ips = @()
    try {
        $ips = @(Get-NetNeighbor -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.State -ne 'Unreachable' -and $_.LinkLayerAddress } |
            ForEach-Object { $_.IPAddress } |
            Where-Object { "$_" -match '^\d{1,3}(\.\d{1,3}){3}$' -and "$_" -notmatch '^(127\.|224\.|255\.|0\.)' })
    } catch { }
    return $ips
}

function Get-BoxInfo([string]$serial) {
    $sh = @'
echo "@@MODEL $(getprop ro.product.model)"
echo "@@IP $(ip -4 addr | grep -o 'inet [0-9.]*' | tr '\n' ' ')"
echo "@@VER $(dumpsys package com.fongmi.android.tv | grep -m1 versionName | tr -d ' ')"
echo "@@RUN $(pidof com.fongmi.android.tv)"
echo "@@CFG"
grep -E 'name="config_[0-9]+"' /data/data/com.fongmi.android.tv/shared_prefs/com.fongmi.android.tv_preferences.xml
echo "@@END"
'@
    $out = @($sh | & $ADB -s $serial shell sh 2>$null)
    $info = [pscustomobject]@{ model = ''; ips = @(); ver = ''; running = $false; pid = ''; configs = @() }
    foreach ($line in $out) {
        $t = ("$line" -replace "`r", '')
        if ($t.StartsWith('@@MODEL ')) { $info.model = $t.Substring(8).Trim() }
        elseif ($t.StartsWith('@@IP ')) {
            $ms = [regex]::Matches($t, '\d{1,3}(\.\d{1,3}){3}')
            $info.ips = @($ms | ForEach-Object { $_.Value } | Where-Object { $_ -notmatch '^127\.' } | Select-Object -Unique)
        }
        elseif ($t.StartsWith('@@VER ')) { $info.ver = ($t.Substring(6).Trim() -replace '^versionName=', '') }
        elseif ($t.StartsWith('@@RUN ')) { $info.pid = $t.Substring(6).Trim(); $info.running = [bool]($info.pid -match '\d+') }
        elseif ($t -match 'name="(config_\d+)">([^<]+)<') {
            $info.configs += [pscustomobject]@{ name = $Matches[1]; url = $Matches[2].Trim() }
        }
    }
    return $info
}

function Get-BoxGatewayResults([string]$serial, [string]$pcIp, [int[]]$ports, [int]$w = 2) {
    $portList = ($ports | Sort-Object) -join ' '
    $sh = @"
for p in $portList; do
  L=`$(printf 'GET / HTTP/1.0\r\nHost: $pcIp\r\nConnection: close\r\n\r\n' | toybox nc -w $w -W 2 $pcIp `$p 2>/dev/null | head -1 | tr -d '\r')
  echo "@@GW `$p `$L"
done
echo "@@END"
"@
    $out = @($sh | & $ADB -s $serial shell sh 2>$null)
    $res = @{}
    foreach ($line in $out) {
        $t = ("$line" -replace "`r", '')
        if ($t -match '^@@GW (\d+) (.*)$') { $res[[int]$Matches[1]] = $Matches[2].Trim() }
    }
    return $res
}

function Invoke-Detection {
    $R = @{}
    $R.time = Get-Date
    $R.pcIps = @(Get-PcIps)
    $R.pcIp = ''
    if ($R.pcIps.Count -gt 0) { $R.pcIp = $R.pcIps[0].ip }

    # ---------- 1. local gateways ----------
    $gws = @()
    foreach ($p in $names.Keys) {
        $tcp = Test-Tcp '127.0.0.1' $p 400
        $code = 0; $site = ''
        if ($tcp) {
            $h = Get-HttpRoot '127.0.0.1' $p 1800
            $code = $h.code; $site = $h.site
        }
        $gws += [pscustomobject]@{ port = $p; name = $names[$p]; tcp = $tcp; code = $code; site = $site }
    }
    $R.gateways = $gws
    $R.gwOkCount = @($gws | Where-Object { $_.tcp -and $_.code -eq 200 }).Count

    # ---------- 2. find TVBox over ADB ----------
    $R.adbExists = Test-Path $ADB
    $R.serial = ''
    $R.adbNote = ''
    if ($R.adbExists) {
        $devs = @(Get-AdbDevices)
        if ($devs.Count -eq 0) {
            $cands = @()
            if ($BoxIp) { $cands += $BoxIp }
            if (Test-Path $BOX_FILE) { $cands += @(Get-Content $BOX_FILE -ErrorAction SilentlyContinue) }
            $cands += @(Get-NeighbourIPs)
            $cands = @($cands | ForEach-Object { "$_".Trim() } | Where-Object { $_ -match '^\d{1,3}(\.\d{1,3}){3}$' } | Select-Object -Unique)
            foreach ($ip in $cands) {
                if (Test-Tcp $ip 5555 300) {
                    $null = & $ADB connect ("{0}:5555" -f $ip) 2>$null
                    $ok = $false
                    for ($i = 0; $i -lt 8; $i++) {
                        Start-Sleep -Milliseconds 400
                        $devs = @(Get-AdbDevices)
                        if ($devs.Count -gt 0) { $ok = $true; break }
                    }
                    if ($ok) { $R.adbNote = "自动连接 $ip:5555"; break }
                }
            }
        } else {
            $R.adbNote = '已连接'
        }
        if ($devs.Count -gt 0) { $R.serial = $devs[0] }
    }
    if ($R.serial) {
        $ipPart = ($R.serial -split ':')[0]
        if ($ipPart -match '^\d{1,3}(\.\d{1,3}){3}$') { try { [IO.File]::WriteAllText($BOX_FILE, $ipPart) } catch { } }
    }

    # ---------- 3. box info + subscription ----------
    $R.box = $null
    if ($R.serial) { $R.box = Get-BoxInfo $R.serial }
    $R.sub = $null
    $R.subUrl = ''
    $R.subName = ''
    $R.subMatchIp = ''
    $R.subMismatch = $false
    $R.subForeign = $false
    $R.subMissingPorts = @()
    if ($R.box -and $R.box.configs.Count -gt 0) {
        $pick = $R.box.configs | Where-Object { $_.url -match '^https?://' -and $_.url -notmatch '\.(png|jpe?g|gif|webp|bmp)(\?|$)' } | Select-Object -First 1
        if (-not $pick) { $pick = $R.box.configs | Where-Object { $_.url -match '^https?://' } | Select-Object -First 1 }
        if ($pick) {
            $R.subUrl = $pick.url
            $R.subName = $pick.name
            $R.sub = Get-SubscriptionInfo $pick.url
            if ($R.sub.code -eq 200 -and $R.sub.ips.Count -gt 0) {
                $pcSet = @($R.pcIps | ForEach-Object { $_.ip })
                $match = @($R.sub.ips | Where-Object { $pcSet -contains (($_ -split ':')[0]) })
                if ($match.Count -gt 0) { $R.subMatchIp = (($match[0] -split ':')[0]) } else { $R.subMismatch = $true }
                $subPorts = @($R.sub.ips | ForEach-Object { ($_ -split ':')[1] } | Where-Object { $_ } | Select-Object -Unique)
                $expectPorts = @($names.Keys | ForEach-Object { [string]$_ })
                try {
                    $cfg = Join-Path 'C:\Users\plsharevme\tvbox-repo' 'tv18.json'
                    if (Test-Path $cfg) {
                        $txt = [IO.File]::ReadAllText($cfg, [Text.Encoding]::UTF8)
                        $used = @([regex]::Matches($txt, 'http://(?:\d{1,3}\.){3}\d{1,3}:(\d{2,5})') | ForEach-Object { $_.Groups[1].Value } | Select-Object -Unique)
                        $exp = @($expectPorts | Where-Object { $used -contains $_ })
                        if ($exp.Count -gt 0) { $expectPorts = $exp }
                    }
                } catch { }
                $R.subExpectedPorts = $expectPorts
                $R.subMissingPorts = @($expectPorts | Where-Object { $subPorts -notcontains $_ })
            }
        }
    }

    # ---------- 4. box -> gateway ----------
    $R.boxGw = @{}
    $R.boxGwIp = ''
    $R.boxGwOkCount = -1
    if ($R.serial -and $R.pcIps.Count -gt 0) {
        $use = $R.pcIps[0]
        if ($R.box) {
            $found = $false
            foreach ($bip in $R.box.ips) {
                if ($found) { break }
                $p24 = (($bip -split '\.')[0..2] -join '.')
                foreach ($pi in $R.pcIps) {
                    if ((($pi.ip -split '\.')[0..2] -join '.') -eq $p24) { $use = $pi; $found = $true; break }
                }
            }
        }
        $R.boxGwIp = $use.ip
        $R.boxGw = Get-BoxGatewayResults $R.serial $use.ip ([int[]]@($names.Keys)) 2
        $okN = 0
        foreach ($k in $R.boxGw.Keys) { if ([string]$R.boxGw[$k] -match '^HTTP/\d+(\.\d+)? 200') { $okN++ } }
        $R.boxGwOkCount = $okN
    }
    return $R
}

function Get-Report($R) {
    $L = New-Object System.Collections.ArrayList
    [void]$L.Add((New-Line 'head' '================  TVBox 连接检测  ================'))
    [void]$L.Add((New-Line 'dim' ('检测时间：{0:yyyy-MM-dd HH:mm:ss}' -f $R.time)))
    foreach ($pi in $R.pcIps) {
        $tag = ''
        if ($pi.defaultRoute) { $tag = '，默认路由' }
        [void]$L.Add((New-Line 'text' ('电脑 IP：{0}（{1}{2}）' -f $pi.ip, $pi.alias, $tag)))
    }

    # ---- 1 local gateways ----
    [void]$L.Add((New-Line 'head' ''))
    [void]$L.Add((New-Line 'head' '【1】本机网关（电脑 127.0.0.1）'))
    foreach ($g in $R.gateways) {
        if ($g.tcp -and $g.code -eq 200) {
            [void]$L.Add((New-Line 'ok' ('  [OK]   {0}  {1,-9}  {2}' -f $g.port, $g.name, $g.site)))
        } elseif ($g.tcp) {
            [void]$L.Add((New-Line 'warn' ('  [WARN] {0}  {1,-9}  TCP 在监听但 HTTP 返回 {2}' -f $g.port, $g.name, $g.code)))
        } else {
            [void]$L.Add((New-Line 'err' ('  [FAIL] {0}  {1,-9}  未监听' -f $g.port, $g.name)))
        }
    }
    $gwKind = 'ok'; if ($R.gwOkCount -lt 9) { $gwKind = 'err' }
    [void]$L.Add((New-Line $gwKind ('  本机网关：{0}/9 正常' -f $R.gwOkCount)))

    # ---- 2 box over adb ----
    [void]$L.Add((New-Line 'head' ''))
    [void]$L.Add((New-Line 'head' '【2】TVBox 盒子（ADB）'))
    if (-not $R.adbExists) {
        [void]$L.Add((New-Line 'warn' '  找不到 C:\adb\adb.exe，无法检测盒子。'))
    } elseif (-not $R.serial) {
        [void]$L.Add((New-Line 'warn' '  未发现已连接的盒子（ADB 无设备）。请确认盒子已开启 ADB 调试并与电脑同网。'))
    } else {
        [void]$L.Add((New-Line 'dim' ('  ADB 设备：{0}（{1}）' -f $R.serial, $R.adbNote)))
        if ($R.box) {
            $state = '未运行（进程不存在）'
            if ($R.box.running) { $state = '运行中' }
            [void]$L.Add((New-Line 'text' ('  型号：{0}    FongMi：{1}    状态：{2}' -f $R.box.model, $R.box.ver, $state)))
            [void]$L.Add((New-Line 'text' ('  盒子 IP：{0}' -f ($R.box.ips -join ', '))))
            if ($R.subName) {
                [void]$L.Add((New-Line 'text' ('  订阅（{0}）：{1}' -f $R.subName, $R.subUrl)))
            } else {
                [void]$L.Add((New-Line 'warn' '  未读取到订阅地址（无 root 权限或 prefs 路径不同）'))
            }
        }
    }

    # ---- 3 subscription ----
    $subIssue = $false
    if ($R.serial -and $R.box) {
        if ($R.sub) {
            $s = $R.sub
            [void]$L.Add((New-Line 'head' ''))
            [void]$L.Add((New-Line 'head' '【3】订阅通道（电脑侧拉取验证）'))
            if ($s.code -eq 200 -and $s.ips.Count -gt 0) {
                if (-not $R.subMismatch) {
                    [void]$L.Add((New-Line 'ok' ('  [OK]   HTTP 200，配置含本机地址 {0}' -f $R.subMatchIp)))
                    if ($R.boxGwIp -and $R.subMatchIp -ne $R.boxGwIp) {
                        $subIssue = $true
                        [void]$L.Add((New-Line 'warn' ('  [WARN] 订阅网关地址是 {0}，但盒子实测能通的电脑地址是 {1}（不同网段）→ 盒子里的网关源会打不开' -f $R.subMatchIp, $R.boxGwIp)))
                        [void]$L.Add((New-Line 'dim' '  → 点「同步IP」或 node tools\update-gateway-ip.mjs --push 改成盒子网段地址，再在盒子刷新订阅'))
                    }
                    if ($R.subMissingPorts.Count -gt 0) {
                        [void]$L.Add((New-Line 'warn' ('  [WARN] 订阅里缺少端口：{0}' -f ($R.subMissingPorts -join ' '))))
                        $subIssue = $true
                    } else {
                        [void]$L.Add((New-Line 'dim' ('  订阅内网关地址：{0}' -f (($s.ips | Select-Object -First 12) -join '  '))))
                    }
                } else {
                    # 订阅本身不是本套 tv18 配置（如第三方 clun/fun.json）：只有本机用户真实装了网关才有问题。
                    # 依据：订阅里带了本仓库私有网段 8080-8088 网关引用（exclude 8084）才算「我们的配置」，
                    # 否则只是用户在盒子里用了别的订阅，不应让整体结论变 warn。
                    $ours = $false
                    foreach ($ipp in $s.ips) {
                        $h = ($ipp -split ':')[0]; $pt = [int](($ipp -split ':')[1])
                        if ($pt -ge 8080 -and $pt -le 8088 -and $h -notmatch '^127\.') { $ours = $true }
                    }
                    if ($ours) {
                        $subIssue = $true
                        [void]$L.Add((New-Line 'err' ('  [FAIL] HTTP 200，但配置指向 {0}，与本机 {1} 不一致' -f (($s.ips | Select-Object -First 6) -join ' '), (@($R.pcIps | ForEach-Object { $_.ip }) -join '/'))))
                        [void]$L.Add((New-Line 'dim' '  → 需要同步网关 IP：菜单 [4]，或 node tools\update-gateway-ip.mjs --push'))
                    } else {
                        $R.subForeign = $true
                        [void]$L.Add((New-Line 'warn' ('  [WARN] 盒子当前订阅不是本套 tv18 网关配置（{0}），里面没有本机网关源' -f $R.subUrl)))
                        [void]$L.Add((New-Line 'dim' '  → 要用网关源，请盒子换回 raw/gh-proxy 的 tv18.json（先删旧配置→清缓存→重贴）'))
                    }
                }
            } elseif ($s.code -eq 403) {
                $subIssue = $true
                [void]$L.Add((New-Line 'err' '  [FAIL] HTTP 403（Cloudflare 质询页）'))
                [void]$L.Add((New-Line 'dim' '  → 不要用 jsDelivr 订阅，改用 raw.githubusercontent.com 或 gh-proxy.org 地址；然后盒子删旧配置→清缓存→重贴'))
            } elseif ($s.code -eq 200) {
                $subIssue = $true
                [void]$L.Add((New-Line 'warn' '  [WARN] HTTP 200，但配置里找不到网关地址（返回的可能是网页或空配置）'))
            } else {
                $subIssue = $true
                [void]$L.Add((New-Line 'warn' ('  [WARN] 电脑侧拉取失败（HTTP {0}），无法验证订阅指向' -f $s.code)))
            }
        }
    }

    # ---- 4 box -> gateway ----
    if ($R.serial -and $R.boxGwIp) {
        [void]$L.Add((New-Line 'head' ''))
        [void]$L.Add((New-Line 'head' ('【4】盒子 → 网关（在盒子里实测 {0}:8080-8088）' -f $R.boxGwIp)))
        if ($R.boxGw.Count -eq 0) {
            [void]$L.Add((New-Line 'err' '  [FAIL] 盒子侧请求没有返回任何结果（toybox nc 不可用？）'))
        } else {
            foreach ($p in ($names.Keys | Sort-Object)) {
                $line = ''
                if ($R.boxGw.ContainsKey([int]$p)) { $line = [string]$R.boxGw[[int]$p] }
                if ($line -match '^HTTP/\d+(\.\d+)? 200') {
                    [void]$L.Add((New-Line 'ok' ('  [OK]   {0}  {1,-9}  {2}' -f $p, $names[$p], $line)))
                } elseif ($line) {
                    [void]$L.Add((New-Line 'warn' ('  [WARN] {0}  {1,-9}  {2}' -f $p, $names[$p], $line)))
                } else {
                    [void]$L.Add((New-Line 'err' ('  [FAIL] {0}  {1,-9}  连不上' -f $p, $names[$p])))
                }
            }
            $bKind = 'ok'; if ($R.boxGwOkCount -ne 9) { $bKind = 'err' }
            [void]$L.Add((New-Line $bKind ('  盒子→网关（{0}）：{1}/9 可通' -f $R.boxGwIp, $R.boxGwOkCount)))
        }
    }

    # ---- verdict ----
    [void]$L.Add((New-Line 'head' ''))
    $v = 'ok'; $t = ''
    if (-not $R.adbExists) {
        $v = 'warn'; $t = ('无法检测 TVBox：缺少 adb.exe。本机网关 {0}/9 正常。' -f $R.gwOkCount)
    } elseif (-not $R.serial -or -not $R.box) {
        $v = 'warn'; $t = ('未发现 TVBox 盒子（ADB 无设备）。本机网关 {0}/9 正常。' -f $R.gwOkCount)
    } elseif ($R.gwOkCount -lt 9) {
        $v = 'err'; $t = ('本机有 {0} 个网关未就绪，TVBox 暂时用不了全部源。请在菜单选 [1] 启动 / [3] 重启。' -f (9 - $R.gwOkCount))
    } elseif ($R.boxGwOkCount -lt 9) {
        $v = 'err'; $t = ('盒子只能连上 {0}/9 个网关。请检查 PC 防火墙是否放行 8080-8088，以及电脑 IP 是否变了（菜单 [4] 同步）。' -f $R.boxGwOkCount)
    } elseif ($subIssue) {
        $v = 'warn'; $t = '盒子到网关 9/9 可通，但订阅通道有问题（见【3】），App 重新拉配置后才会用新地址。'
    } elseif ($R.subForeign) {
        $v = 'warn'; $t = '盒子到网关 9/9 可通，但盒子当前订阅是第三方的、不含本机网关源（见【3】）；要用网关源请换回 tv18.json。'
    } else {
        $v = 'ok'; $t = 'TVBox 可以正常连上全部 9 个网关，链路正常。'
    }
    [void]$L.Add((New-Line ('verdict-' + $v) ('【结论】' + $t)))
    return $L
}

function Write-ConsoleReport($lines) {
    foreach ($l in $lines) {
        switch ($l.kind) {
            'head'         { Write-Host $l.text -ForegroundColor Cyan }
            'ok'           { Write-Host $l.text -ForegroundColor Green }
            'warn'         { Write-Host $l.text -ForegroundColor Yellow }
            'err'          { Write-Host $l.text -ForegroundColor Red }
            'dim'          { Write-Host $l.text -ForegroundColor DarkGray }
            'verdict-ok'   { Write-Host $l.text -ForegroundColor Green }
            'verdict-warn' { Write-Host $l.text -ForegroundColor Yellow }
            'verdict-err'  { Write-Host $l.text -ForegroundColor Red }
            default        { Write-Host $l.text }
        }
    }
}

function Get-GwUpCount {
    $n = 0
    foreach ($p in $names.Keys) { if (Test-Tcp '127.0.0.1' $p 250) { $n++ } }
    return $n
}

function Start-GatewayHidden {
    # Kick start-all-hidden.vbs (9 gateways + IP sync) without any console window.
    $vbs = Join-Path $BASE 'start-all-hidden.vbs'
    if (-not (Test-Path $vbs)) { return $null }
    try { return Start-Process -FilePath 'wscript.exe' -ArgumentList ('"' + $vbs + '"') -PassThru -WindowStyle Hidden } catch { return $null }
}

function Show-Gui {
    Add-Type -AssemblyName System.Windows.Forms
    Add-Type -AssemblyName System.Drawing
    try { [System.Windows.Forms.Application]::EnableVisualStyles() } catch { }

    $form = New-Object System.Windows.Forms.Form
    $form.Text = 'TVBox 连接检测'
    $form.StartPosition = 'CenterScreen'
    $form.ClientSize = New-Object System.Drawing.Size(880, 636)
    $form.MinimumSize = New-Object System.Drawing.Size(880, 540)
    $form.TopMost = $true
    $form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 9.5)

    # one-line live status: what the window is doing right now / verdict of last detection
    $lblState = New-Object System.Windows.Forms.Label
    $lblState.Location = New-Object System.Drawing.Point(10, 9)
    $lblState.Size = New-Object System.Drawing.Size(860, 22)
    $lblState.Anchor = 'Top, Left, Right'
    $lblState.Text = '正在检查网关状态...'
    $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
    $lblState.AutoEllipsis = $true

    $rtb = New-Object System.Windows.Forms.RichTextBox
    $rtb.Location = New-Object System.Drawing.Point(8, 36)
    $rtb.Size = New-Object System.Drawing.Size(864, 496)
    $rtb.Anchor = 'Top, Bottom, Left, Right'
    $rtb.ReadOnly = $true
    $rtb.BackColor = [System.Drawing.Color]::White
    $rtb.BorderStyle = 'FixedSingle'
    $rtb.Font = New-Object System.Drawing.Font('Microsoft YaHei UI', 10)
    $rtb.WordWrap = $false
    $rtb.DetectUrls = $false
    $rtb.Text = '正在检测 TVBox 连接，请稍候...'

    $mkBtn = {
        param([string]$text, [int]$x, [int]$y, [string]$anchor = 'Bottom, Left')
        $b = New-Object System.Windows.Forms.Button
        $b.Text = $text
        $b.Location = New-Object System.Drawing.Point($x, $y)
        $b.Size = New-Object System.Drawing.Size(112, 34)
        $b.Anchor = $anchor
        return $b
    }

    # row 1: gateway control (the old launcher dialog's functions + the menu's useful ones)
    $btnStart   = & $mkBtn '启动全部'      8 546
    $btnRestart = & $mkBtn '重启全部'    126 546
    $btnStop    = & $mkBtn '关闭全部进程' 244 546
    $btnKeep    = & $mkBtn '保持运行'    362 546
    $btnSync    = & $mkBtn '同步IP'      480 546
    $btnLogs    = & $mkBtn '打开日志目录' 598 546
    $btnChrome  = & $mkBtn '关闭网关Chrome' 716 546

    # row 2: report actions
    $btnRe    = & $mkBtn '重新检测' 520 590 'Bottom, Right'
    $btnCopy  = & $mkBtn '复制结果' 640 590 'Bottom, Right'
    $btnClose = & $mkBtn '关闭'     760 590 'Bottom, Right'

    $script:lastReportText = ''
    $script:boldFont = New-Object System.Drawing.Font('Microsoft YaHei UI', 10, [System.Drawing.FontStyle]::Bold)
    $script:busy = $false
    $script:op = $null
    $script:timer = New-Object System.Windows.Forms.Timer
    $script:timer.Interval = 800

    $render = {
        param($R)
        $lines = @(Get-Report $R)
        $rtb.Clear()
        foreach ($l in $lines) {
            $color = [System.Drawing.Color]::Black
            $f = $rtb.Font
            switch ($l.kind) {
                'head'         { $color = [System.Drawing.Color]::FromArgb(0, 70, 140); $f = $script:boldFont }
                'ok'           { $color = [System.Drawing.Color]::FromArgb(0, 120, 50) }
                'warn'         { $color = [System.Drawing.Color]::FromArgb(190, 90, 0) }
                'err'          { $color = [System.Drawing.Color]::FromArgb(190, 30, 30) }
                'dim'          { $color = [System.Drawing.Color]::Gray }
                'verdict-ok'   { $color = [System.Drawing.Color]::FromArgb(0, 120, 50); $f = $script:boldFont }
                'verdict-warn' { $color = [System.Drawing.Color]::FromArgb(190, 90, 0); $f = $script:boldFont }
                'verdict-err'  { $color = [System.Drawing.Color]::FromArgb(190, 30, 30); $f = $script:boldFont }
            }
            $rtb.SelectionStart = $rtb.TextLength
            $rtb.SelectionLength = 0
            $rtb.SelectionColor = $color
            $rtb.SelectionFont = $f
            $rtb.AppendText($l.text + "`r`n")
        }
        $rtb.SelectionStart = 0
        $rtb.SelectionLength = 0
        $rtb.ScrollToCaret()
        $script:lastReportText = ((@($lines) | ForEach-Object { $_.text }) -join "`r`n")
        try { [IO.File]::WriteAllText((Join-Path $BASE 'last-detect.log'), $script:lastReportText, (New-Object System.Text.UTF8Encoding($false))) } catch { }
        $vd = @($lines | Where-Object { $_.kind -like 'verdict-*' } | Select-Object -First 1)
        if ($vd.Count -gt 0) {
            $lblState.Text = ('检测完成 {0:HH:mm:ss} · {1}' -f $R.time, ($vd[0].text -replace '^【结论】', ''))
            switch ($vd[0].kind) {
                'verdict-ok'   { $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 120, 50) }
                'verdict-warn' { $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 90, 0) }
                default        { $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30) }
            }
        }
    }

    $update = {
        $script:busy = $true
        try {
            $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
            $lblState.Text = '正在检测 TVBox 连接，请稍候...'
            $rtb.Text = '正在检测 TVBox 连接，请稍候...'
            $rtb.Refresh(); $lblState.Refresh()
            [System.Windows.Forms.Application]::DoEvents()
            $R = $null
            try { $R = Invoke-Detection } catch { $R = $null }
            if ($R) {
                & $render $R
            } else {
                $rtb.Text = '检测过程出错（请查看 tvbox-detect.ps1）。'
                $lblState.Text = '检测出错（请查看 tvbox-detect.ps1）'
                $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30)
            }
        } finally {
            $script:busy = $false
        }
    }

    # start all gateways hidden, then keep polling ports (timer) until they are up
    $beginStart = {
        $script:busy = $true
        $p = Start-GatewayHidden
        if (-not $p) {
            $script:busy = $false
            $lblState.Text = '找不到 start-all-hidden.vbs，无法启动网关'
            $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30)
            return
        }
        $script:op = @{ kind = 'start'; proc = $p; started = Get-Date; lastUp = -1 }
        $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
        $lblState.Text = '正在后台启动网关（约 50 秒）...'
        $script:timer.Start()
    }

    $beginStop = {
        param([string]$purpose)
        $script:busy = $true
        $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
        $lblState.Text = '正在关闭全部网关进程...'
        try {
            $p = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', (Join-Path $BASE 'status.ps1'), '-Stop') -WindowStyle Hidden -PassThru
            try { [void]$p.Handle } catch { }  # PS 5.1: must touch Handle before exit, else ExitCode is $null after exit
            $script:op = @{ kind = 'proc'; purpose = $purpose; proc = $p }
            $script:timer.Start()
        } catch {
            $script:busy = $false
            $lblState.Text = '无法调用 status.ps1 -Stop'
            $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30)
        }
    }

    $script:timer.Add_Tick({
        $op = $script:op
        if (-not $op) { $script:timer.Stop(); return }

        if ($op.kind -eq 'start') {
            $n = Get-GwUpCount
            if ($n -ne $op.lastUp) {
                $op.lastUp = $n
                $lblState.Text = ('正在后台启动网关... 就绪 {0}/9' -f $n)
            }
            $elapsed = ((Get-Date) - $op.started).TotalSeconds
            if ($op.proc.HasExited -or $elapsed -gt 180) {
                $script:timer.Stop()
                $script:op = $null
                $script:busy = $false
                if ($n -ge $names.Count) { $lblState.Text = '网关已启动（9/9），正在检测...' }
                else { $lblState.Text = ('网关启动等待结束：就绪 {0}/9，正在检测...' -f $n) }
                [System.Windows.Forms.Application]::DoEvents()
                & $update
            }
            return
        }

        if ($op.kind -eq 'proc') {
            if (-not $op.proc.HasExited) { return }
            $script:timer.Stop()
            $code = $op.proc.ExitCode
            $purpose = $op.purpose
            $script:op = $null
            $script:busy = $false
            switch ($purpose) {
                'stop' {
                    [System.Windows.Forms.Application]::DoEvents()
                    & $update
                }
                'stop_for_restart' {
                    & $beginStart
                }
                'sync' {
                    $tail = ''
                    foreach ($lf in @('last-ip-sync.log', 'last-ip-sync.err')) {
                        try {
                            $t = @([IO.File]::ReadAllLines((Join-Path $BASE $lf), [Text.Encoding]::UTF8) | Where-Object { $_.Trim() } | Select-Object -Last 1)
                            if ($t.Count -gt 0) { $tail = [string]$t[0]; break }
                        } catch { }
                    }
                    if ($code -eq 0) {
                        $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 120, 50)
                        $lblState.Text = ('[OK] 网关 IP 已同步{0}' -f $(if ($tail) { ' · ' + $tail.Trim() } else { '' }))
                    } else {
                        $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 90, 0)
                        $lblState.Text = ('[!] IP 同步失败（exit {0}）{1}' -f $code, $(if ($tail) { ' · ' + $tail.Trim() } else { '，见 last-ip-sync.log' }))
                    }
                }
                'chrome' {
                    $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
                    $lblState.Text = ('已清理网关专用 Chrome{0}（你自己的 Chrome 不受影响）' -f $(if ($code -eq 0) { '' } else { '（部分未关闭）' }))
                }
            }
        }
    })

    $btnStart.Add_Click({
        if ($script:busy) { return }
        & $beginStart
    })
    $btnRestart.Add_Click({
        if ($script:busy) { return }
        & $beginStop 'stop_for_restart'
    })
    $btnStop.Add_Click({
        if ($script:busy) { return }
        & $beginStop 'stop'
    })
    $btnKeep.Add_Click({
        if ($script:busy) { return }
        # "keep running" = change nothing, just refresh the report
        & $update
    })
    $btnSync.Add_Click({
        if ($script:busy) { return }
        $repo = 'C:\Users\plsharevme\tvbox-repo'
        if (-not (Test-Path (Join-Path $repo 'tools\update-gateway-ip.mjs'))) {
            $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30)
            $lblState.Text = ('[!] 找不到仓库 {0}' -f $repo)
            return
        }
        $script:busy = $true
        $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
        $lblState.Text = '正在同步网关 IP（推送配置，可能需要十几秒）...'
        try {
            $p = Start-Process -FilePath 'node' -ArgumentList @('tools\update-gateway-ip.mjs', '--push') -WorkingDirectory $repo -RedirectStandardOutput (Join-Path $BASE 'last-ip-sync.log') -RedirectStandardError (Join-Path $BASE 'last-ip-sync.err') -WindowStyle Hidden -PassThru
            try { [void]$p.Handle } catch { }  # see $beginStop: keeps ExitCode readable after exit
            $script:op = @{ kind = 'proc'; purpose = 'sync'; proc = $p }
            $script:timer.Start()
        } catch {
            $script:busy = $false
            $lblState.Text = '[!] 无法启动 node，同步失败'
            $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30)
        }
    })
    $btnLogs.Add_Click({
        try { Start-Process -FilePath 'explorer.exe' -ArgumentList ('"' + $BASE + '"') } catch { }
    })
    $btnChrome.Add_Click({
        if ($script:busy) { return }
        $script:busy = $true
        $lblState.ForeColor = [System.Drawing.Color]::FromArgb(0, 70, 140)
        $lblState.Text = '正在清理网关专用 Chrome...'
        try {
            $p = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden', '-File', (Join-Path $BASE 'clean-chrome.ps1'), '-Quiet') -WindowStyle Hidden -PassThru
            try { [void]$p.Handle } catch { }  # see $beginStop: keeps ExitCode readable after exit
            $script:op = @{ kind = 'proc'; purpose = 'chrome'; proc = $p }
            $script:timer.Start()
        } catch {
            $script:busy = $false
            $lblState.Text = '无法调用 clean-chrome.ps1'
            $lblState.ForeColor = [System.Drawing.Color]::FromArgb(190, 30, 30)
        }
    })
    $btnRe.Add_Click({
        if ($script:busy) { return }
        & $update
    })
    $btnCopy.Add_Click({ try { [System.Windows.Forms.Clipboard]::SetText($script:lastReportText) } catch { } })
    $btnClose.Add_Click({ $script:timer.Stop(); $form.Close() })

    $form.Controls.AddRange(@($lblState, $rtb, $btnStart, $btnRestart, $btnStop, $btnKeep, $btnSync, $btnLogs, $btnChrome, $btnRe, $btnCopy, $btnClose))
    $form.AcceptButton = $btnRe
    $form.CancelButton = $btnClose
    $form.Add_Shown({
        # wscript starts powershell with -WindowStyle Hidden: WinForms honors that
        # STARTUPINFO show state on the first form and opens it minimized (invisible
        # except in the taskbar). Force the window visible before doing anything else.
        try {
            if (-not ('TvBoxShowWindow' -as [type])) {
                Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public class TvBoxShowWindow {
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
}
"@
            }
            [void][TvBoxShowWindow]::ShowWindow($form.Handle, 9)   # SW_RESTORE
            $form.WindowState = [System.Windows.Forms.FormWindowState]::Normal
            [void][TvBoxShowWindow]::ShowWindow($form.Handle, 5)   # SW_SHOW
            [void][TvBoxShowWindow]::SetForegroundWindow($form.Handle)
        } catch { }
        try { $form.Activate() } catch { }
        if ($Auto) {
            # double-click flow: gateways already running -> keep them and just detect;
            # otherwise start them hidden first, then detect (no launcher dialog any more).
            $up = Get-GwUpCount
            if ($up -ge $names.Count) {
                & $update
            } else {
                $lblState.Text = ('网关未全部运行（就绪 {0}/9），正在后台启动...' -f $up)
                [System.Windows.Forms.Application]::DoEvents()
                & $beginStart
            }
        } else {
            & $update
        }
    })
    [void]$form.ShowDialog()
    $script:timer.Stop()
    $script:timer.Dispose()
}

if ($Gui) {
    Show-Gui
} else {
    $R = Invoke-Detection
    $lines = @(Get-Report $R)
    Write-ConsoleReport $lines
}
