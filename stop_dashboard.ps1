$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $ProjectDir ".strategy-designer.pid"
$PortFile = Join-Path $ProjectDir ".strategy-designer.port"
$LegacyPidFile = Join-Path $ProjectDir ".channel-edge.pid"
$LegacyPortFile = Join-Path $ProjectDir ".channel-edge.port"

$ActivePidFile = if (Test-Path -LiteralPath $PidFile) { $PidFile } elseif (Test-Path -LiteralPath $LegacyPidFile) { $LegacyPidFile } else { $null }
if (-not $ActivePidFile) {
    Write-Host "Strategy Designer is not running, or its PID file is missing."
    exit 0
}

$ActivePortFile = if ($ActivePidFile -eq $LegacyPidFile) { $LegacyPortFile } else { $PortFile }
$DashboardPid = [int](Get-Content -LiteralPath $ActivePidFile -Raw)
$Process = Get-Process -Id $DashboardPid -ErrorAction SilentlyContinue
if ($Process) {
    Stop-Process -Id $DashboardPid
    Write-Host "Strategy Designer stopped (PID $DashboardPid)."
}
else {
    Write-Host "The saved Strategy Designer process is no longer running."
}

Remove-Item -LiteralPath $ActivePidFile -Force
Remove-Item -LiteralPath $ActivePortFile -Force -ErrorAction SilentlyContinue
