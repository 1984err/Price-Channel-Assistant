param(
    [int]$Port = 0,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$PidFile = Join-Path $ProjectDir ".strategy-designer.pid"
$PortFile = Join-Path $ProjectDir ".strategy-designer.port"
$LegacyPidFile = Join-Path $ProjectDir ".channel-edge.pid"
$LegacyPortFile = Join-Path $ProjectDir ".channel-edge.port"

if (-not (Test-Path -LiteralPath $PythonExe)) {
    throw "Project environment not found. Run: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
}

$ExistingPidFile = if (Test-Path -LiteralPath $PidFile) { $PidFile } elseif (Test-Path -LiteralPath $LegacyPidFile) { $LegacyPidFile } else { $null }
if ($ExistingPidFile) {
    $ExistingPortFile = if ($ExistingPidFile -eq $LegacyPidFile) { $LegacyPortFile } else { $PortFile }
    $ExistingPid = [int](Get-Content -LiteralPath $ExistingPidFile -Raw)
    $ExistingProcess = Get-Process -Id $ExistingPid -ErrorAction SilentlyContinue
    if ($ExistingProcess) {
        $ExistingPort = if (Test-Path -LiteralPath $ExistingPortFile) { Get-Content -LiteralPath $ExistingPortFile -Raw } else { "unknown" }
        Write-Host "Market Research Hub is already running (PID $ExistingPid, port $ExistingPort)."
        if (-not $NoBrowser -and $ExistingPort -ne "unknown") {
            Start-Process "http://127.0.0.1:$ExistingPort"
        }
        exit 0
    }
    Remove-Item -LiteralPath $ExistingPidFile -Force
    Remove-Item -LiteralPath $ExistingPortFile -Force -ErrorAction SilentlyContinue
}

function Test-PortAvailable([int]$Candidate) {
    $Listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Candidate)
    try {
        $Listener.Start()
        return $true
    }
    catch {
        return $false
    }
    finally {
        $Listener.Stop()
    }
}

if ($Port -eq 0) {
    foreach ($Candidate in 8510..8599) {
        if (Test-PortAvailable $Candidate) {
            $Port = $Candidate
            break
        }
    }
}
elseif (-not (Test-PortAvailable $Port)) {
    throw "Port $Port is already in use. Omit -Port to choose an available port automatically."
}

if ($Port -eq 0) {
    throw "No available dashboard port found in the range 8510-8599."
}

$Arguments = @(
    "-m", "streamlit", "run", "app.py",
    "--server.address", "127.0.0.1",
    "--server.port", "$Port",
    "--server.headless", "true",
    "--browser.gatherUsageStats", "false"
)

$Process = Start-Process -FilePath $PythonExe -ArgumentList $Arguments -WorkingDirectory $ProjectDir -WindowStyle Hidden -PassThru
Set-Content -LiteralPath $PidFile -Value $Process.Id
Set-Content -LiteralPath $PortFile -Value $Port

$Url = "http://127.0.0.1:$Port"
Write-Host "Market Research Hub started at $Url (PID $($Process.Id))."
Write-Host "Stop it with: .\stop_dashboard.cmd"
Start-Sleep -Milliseconds 900
if (-not $NoBrowser) {
    Start-Process $Url
}
