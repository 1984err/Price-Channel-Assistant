$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $ProjectDir ".channel-edge.pid"
$PortFile = Join-Path $ProjectDir ".channel-edge.port"

if (-not (Test-Path -LiteralPath $PidFile)) {
    Write-Host "Price Channel Assistant is not running, or its PID file is missing."
    exit 0
}

$DashboardPid = [int](Get-Content -LiteralPath $PidFile -Raw)
$Process = Get-Process -Id $DashboardPid -ErrorAction SilentlyContinue
if ($Process) {
    Stop-Process -Id $DashboardPid
    Write-Host "Price Channel Assistant stopped (PID $DashboardPid)."
}
else {
    Write-Host "The saved Price Channel Assistant process is no longer running."
}

Remove-Item -LiteralPath $PidFile -Force
Remove-Item -LiteralPath $PortFile -Force -ErrorAction SilentlyContinue
