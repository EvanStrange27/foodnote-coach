param(
    [Parameter(Mandatory, Position=0)][string]$Address,
    [ValidateRange(1, 65535)][int]$Port = 47321,
    [switch]$Install
)

$ErrorActionPreference = 'Stop'
$ip = [Net.IPAddress]::Parse($Address)
if ($ip.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) { throw '请选择本机的 IPv4 地址。' }
$Address = $ip.ToString()
$root = $PSScriptRoot
$url = "https://${Address}:$Port"

if ($Install) {
    $hostExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = "-NoProfile -NonInteractive -STA -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$PSCommandPath`" -Address $Address -Port $Port"
    $shell = New-Object -ComObject WScript.Shell
    foreach ($folder in @('Startup', 'Programs')) {
        $link = $shell.CreateShortcut((Join-Path ([Environment]::GetFolderPath($folder)) '食记服务器.lnk'))
        $link.TargetPath = $hostExe
        $link.WorkingDirectory = $root
        $link.Arguments = $arguments
        $link.Description = '查看和管理食记配对服务器'
        $link.IconLocation = "$env:SystemRoot\System32\imageres.dll,3"
        $link.WindowStyle = 7
        $link.Save()
    }
    Start-Process -FilePath $hostExe -ArgumentList $arguments -WorkingDirectory $root -WindowStyle Hidden
    Write-Output "已安装食记服务器托盘 $url"
    return
}

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$sha = [Security.Cryptography.SHA256]::Create()
$key = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($root.ToUpperInvariant()))).Replace('-', '')
$sha.Dispose()
$mutex = [Threading.Mutex]::new($false, "Local\FoodNoteTray-$key")
try { $singleInstance = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $singleInstance = $true }
if (-not $singleInstance) { $mutex.Dispose(); return }

$private = Join-Path $root 'private'
[void][IO.Directory]::CreateDirectory($private)
$log = Join-Path $private 'receiver-tray.log'
$paused = Join-Path $private 'receiver.paused'
$script:wanted = -not (Test-Path -LiteralPath $paused)
$script:operation = $null
$script:nextCheck = [DateTime]::MinValue
$script:lastStatus = ''

function Write-TrayLog([string]$Text) {
    [IO.File]::AppendAllText($log, ('{0:yyyy-MM-dd HH:mm:ss zzz} {1}{2}' -f [DateTimeOffset]::Now, $Text, [Environment]::NewLine))
}

function Open-TrayLog([string]$File) {
    if (-not (Test-Path -LiteralPath $File)) { [IO.File]::AppendAllText($File, '') }
    Start-Process notepad.exe -ArgumentList ('"' + $File + '"') -WindowStyle Normal
}

$check = {
    param($root, $address, $port, $url, $wanted, $action)
    $ErrorActionPreference = 'Stop'
    . (Join-Path $root 'scripts\health-listener.ps1')
    $coach = Join-Path $root 'coach.py'
    $listener = Get-HealthListener $address $port $coach
    $mine = $listener -and $listener.Project -and $listener.Address -eq $address
    if ($mine -and $action -in @('停止', '重启')) {
        Stop-HealthListener $listener
        $listener = Get-HealthListener $address $port $coach
        $mine = $false
    }

    $addresses = [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces() |
        ForEach-Object { $_.GetIPProperties().UnicastAddresses } |
        ForEach-Object { $_.Address.ToString() }
    if ($address -notin $addresses) {
        return [pscustomobject]@{ State='等待本机地址'; Detail="网卡尚未分配 $address"; Owned=$mine; Level='Warning' }
    }
    if ($listener -and -not $mine) {
        return [pscustomobject]@{ State='监听地址冲突'; Detail="端口 $port 当前由 $($listener.Address) 上的进程使用"; Owned=$false; Level='Error' }
    }
    if (-not $listener) {
        if (-not $wanted) {
            return [pscustomobject]@{ State='已停止'; Detail='自动启动已暂停'; Owned=$false; Level='Application' }
        }
        & (Join-Path $root 'start-health.ps1') -Address $address -Port $port | Out-Null
        $listener = Get-HealthListener $address $port $coach
        $mine = $listener -and $listener.Project -and $listener.Address -eq $address
    }

    # This unauthenticated local probe expects the receiver to reject the request with HTTP 401.
    $curl = Join-Path $env:SystemRoot 'System32\curl.exe'
    $code = & $curl --noproxy '*' --insecure --silent --output NUL --max-time 4 --write-out '%{http_code}' `
        --header 'Content-Type: application/json' --data '{}' "$url/v1/reports"
    if ($mine -and $LASTEXITCODE -eq 0 -and $code -eq '401') {
        return [pscustomobject]@{ State='运行中'; Detail="HTTPS 正常 · PID $($listener.ProcessId)"; Owned=$true; Level='Information' }
    }
    [pscustomobject]@{ State='服务未就绪'; Detail='HTTPS 探测无预期响应'; Owned=$mine; Level='Error' }
}

function Start-TrayCheck([string]$Action = '') {
    if ($script:operation) { return }
    if ($Action -in @('启动', '重启', '停止')) {
        $script:wanted = $Action -ne '停止'
        if ($script:wanted) { [IO.File]::Delete($paused) }
        else { [IO.File]::WriteAllText($paused, '') }
        Write-TrayLog "执行$Action"
        $status.Text = "正在$Action…"
    }
    foreach ($item in @($start, $stop, $restart, $refresh, $quit)) { $item.Enabled = $false }
    $worker = [PowerShell]::Create()
    [void]$worker.AddScript($check.ToString()).AddArgument($root).AddArgument($Address).AddArgument($Port).
        AddArgument($url).AddArgument($script:wanted).AddArgument($Action)
    $script:operation = @{ Worker=$worker; Async=$worker.BeginInvoke() }
}

function Complete-TrayCheck {
    $worker = $script:operation.Worker
    try {
        $result = $worker.EndInvoke($script:operation.Async) | Select-Object -Last 1
        if ($worker.HadErrors -or -not $result) { throw ($worker.Streams.Error | Select-Object -First 1) }
    } catch {
        $result = [pscustomobject]@{ State='操作失败'; Detail='详见托盘和接收端日志'; Owned=$false; Level='Error' }
        $errorText = $_.Exception.Message -replace '\s+', ' '
        if ($errorText -ne $script:lastError) { Write-TrayLog $errorText }
        $script:lastError = $errorText
    } finally {
        $worker.Dispose()
        $script:operation = $null
    }
    $text = "$($result.State) · $($result.Detail)"
    if ($text -ne $script:lastStatus) { Write-TrayLog $text; $script:lastStatus = $text }
    $status.Text = $text
    $tray.Text = "食记服务器 · $($result.State)"
    $tray.Icon = [Drawing.SystemIcons]::($result.Level)
    $start.Enabled = -not $result.Owned
    $stop.Enabled = $script:wanted -or $result.Owned
    $restart.Enabled = $result.Owned
    $refresh.Enabled = $true
    $quit.Enabled = $true
    $seconds = if ($result.State -eq '操作失败') { 30 } else { 10 }
    $script:nextCheck = [DateTime]::UtcNow.AddSeconds($seconds)
}

$app = [Windows.Forms.ApplicationContext]::new()
$tray = [Windows.Forms.NotifyIcon]::new()
$timer = [Windows.Forms.Timer]::new()
$menu = [Windows.Forms.ContextMenuStrip]::new()
$status = $menu.Items.Add('正在检查食记服务器…')
$status.Enabled = $false
$endpoint = $menu.Items.Add($url)
$endpoint.Enabled = $false
[void]$menu.Items.Add([Windows.Forms.ToolStripSeparator]::new())
$start = $menu.Items.Add('启动服务器')
$stop = $menu.Items.Add('停止服务器')
$restart = $menu.Items.Add('重启服务器')
$refresh = $menu.Items.Add('立即检查')
$copy = $menu.Items.Add('复制服务器地址')
$logs = $menu.Items.Add('查看日志')
$trayLog = $logs.DropDownItems.Add('托盘状态')
$serverLog = $logs.DropDownItems.Add('接收端运行日志')
$errorLog = $logs.DropDownItems.Add('接收端错误日志')
$quit = $menu.Items.Add('退出托盘（服务器继续运行）')
$start.add_Click({ Start-TrayCheck '启动' })
$stop.add_Click({ Start-TrayCheck '停止' })
$restart.add_Click({ Start-TrayCheck '重启' })
$refresh.add_Click({ Start-TrayCheck })
$copy.add_Click({ [Windows.Forms.Clipboard]::SetText($url) })
$trayLog.add_Click({ Open-TrayLog $log })
$serverLog.add_Click({ Open-TrayLog (Join-Path $private 'receiver.stdout') })
$errorLog.add_Click({ Open-TrayLog (Join-Path $private 'receiver.stderr') })
$quit.add_Click({ $app.ExitThread() })
$tray.add_DoubleClick({ Start-TrayCheck })
$tray.ContextMenuStrip = $menu
$tray.Icon = [Drawing.SystemIcons]::Application
$tray.Text = '食记服务器'
$tray.Visible = $true
$timer.Interval = 500
$timer.add_Tick({
    if ($script:operation) {
        if ($script:operation.Async.IsCompleted) { Complete-TrayCheck }
    } elseif ([DateTime]::UtcNow -ge $script:nextCheck) { Start-TrayCheck }
})

try {
    Write-TrayLog "托盘已启动 $url"
    Start-TrayCheck
    $timer.Start()
    [Windows.Forms.Application]::Run($app)
} finally {
    $timer.Dispose()
    $tray.Dispose()
    $menu.Dispose()
    $app.Dispose()
    if ($script:operation) { $script:operation.Worker.Dispose() }
    $mutex.ReleaseMutex()
    $mutex.Dispose()
}
