$ErrorActionPreference = "Continue"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonExe = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$Supervisor = Join-Path $ProjectDir "collector_supervisor.py"

if (-not (Test-Path -LiteralPath $PythonExe)) { exit 1 }

& $PythonExe $Supervisor
exit $LASTEXITCODE
