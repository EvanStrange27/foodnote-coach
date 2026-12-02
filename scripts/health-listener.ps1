function Get-HealthListener([string]$Address, [int]$Port, [string]$Coach) {
    $listeners = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
    $listener = $listeners | Where-Object LocalAddress -eq $Address | Select-Object -First 1
    if (-not $listener) { $listener = $listeners | Select-Object -First 1 }
    if (-not $listener) { return }

    $owner = Get-CimInstance Win32_Process -Filter ('ProcessId=' + $listener.OwningProcess)
    $command = '"?' + [regex]::Escape($Coach) + '"?\s+health-serve(?:\s|$)'
    [pscustomobject]@{
        Address = $listener.LocalAddress
        ProcessId = $listener.OwningProcess
        Project = $owner.Name -in @('python.exe', 'pythonw.exe') -and $owner.CommandLine -match $command
    }
}

function Stop-HealthListener($Listener) {
    if (-not $Listener.Project) { throw '端口由其他进程占用。' }
    Stop-Process -Id $Listener.ProcessId
    Wait-Process -Id $Listener.ProcessId -Timeout 5 -ErrorAction SilentlyContinue
}
