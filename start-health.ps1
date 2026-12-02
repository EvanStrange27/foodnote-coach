param([string]$Address, [int]$Port = 47321, [switch]$Pair, [switch]$Restart)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
. (Join-Path $root 'scripts\health-listener.ps1')
$coach = Join-Path $root 'coach.py'
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw '请先按 README 在项目内安装接收端依赖。' }
if (-not $Address) {
    $net = Get-NetIPConfiguration | Where-Object { $_.NetAdapter.HardwareInterface -and $_.IPv4DefaultGateway }
    $ips = @($net | ForEach-Object { $_.IPv4Address.IPAddress } | Where-Object { $_ })
    if ($ips.Count -ne 1) { throw ('请通过 -Address 指定与手机同网的地址。候选：' + ($ips -join '、')) }
    $Address = $ips[0]
}
$ipv4 = [System.Net.IPAddress]::Parse($Address)
if ($ipv4.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or $Port -lt 1 -or $Port -gt 65535) {
    throw '请输入有效的局域网 IPv4 和端口。'
}
$active = Get-HealthListener $Address $Port $coach
if ($active) {
    if (-not $active.Project) {
        throw '端口已被其他进程占用，请选择其他端口。'
    }
    if (-not $Pair -and -not $Restart) { Write-Output "接收端已运行 https://$($active.Address):$Port"; return }
    Stop-HealthListener $active
}
$private = Join-Path $root 'private'
[void][IO.Directory]::CreateDirectory($private)
$arguments = @('-X', 'utf8', '-u', ('"' + $coach + '"'), 'health-serve', '--host', $Address, '--port', $Port)
if ($Pair) { $arguments += '--pair' }
$log = Join-Path $private 'receiver.stderr'
$output = Join-Path $private 'receiver.stdout'
foreach ($path in @($log, $output)) {
    if ((Test-Path -LiteralPath $path) -and (Get-Item -LiteralPath $path).Length) {
        Copy-Item -LiteralPath $path -Destination ($path + '.previous') -Force
    }
}
$options = @{FilePath=$python; ArgumentList=$arguments; WorkingDirectory=$root; WindowStyle='Hidden'
             RedirectStandardOutput=$output; RedirectStandardError=$log; PassThru=$true}
$proc = Start-Process @options
for ($attempt = 0; $attempt -lt 20; $attempt++) {
    Start-Sleep -Milliseconds 250
    if ($proc.HasExited) {
        $details = Get-Content -LiteralPath $log -Raw -Encoding UTF8
        if (-not $details) { $details = "接收端提前退出（$($proc.ExitCode)）。" }
        throw $details
    }
    if (Get-NetTCPConnection -State Listen -LocalAddress $Address -LocalPort $Port -ErrorAction SilentlyContinue) {
        Write-Output "接收端已运行 https://$($Address):$Port"
        if ($Pair) { Write-Output (Join-Path $private "iPhone配对-$Port.svg") }
        return
    }
}
throw "尚未监听，请查看 $log"
