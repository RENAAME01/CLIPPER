param(
    [Parameter(Position = 0)]
    [string]$Project = "."
)

$skillDir = Split-Path -Parent $PSScriptRoot
$pyScript = Join-Path $PSScriptRoot "voice_puck.py"
$fh = Join-Path $HOME ".faceless-shorts"
$pyExe = Join-Path $fh "venv\Scripts\python.exe"

$env:PYTHONUNBUFFERED = "1"

if (Test-Path $pyExe) {
    & $pyExe $pyScript $Project
} else {
    & python $pyScript $Project
}
