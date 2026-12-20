# AgentluoChat-Lite Windows one-directory build script.
# Run from anywhere:  .\scripts\build_agentluochat_windows.ps1
# Requires installed dependencies and PyInstaller in the active Python environment.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not (Test-Path "resources/song_pack/catalog.json")) {
    Write-Warning "resources/song_pack/catalog.json is missing; the build will have no singable segments."
}
$env:PYTHONPATH = (Join-Path $root "src")
python -m PyInstaller --noconfirm --clean --windowed --name AgentluoChat-Lite `
    --collect-all live2d --collect-all chromadb --collect-all OpenGL `
    --add-data "resources;resources" `
    --hidden-import "agentluo_lite.__main__" `
    scripts/launch_agentluochat_lite.py
Write-Host "Output: $root\dist\AgentluoChat-Lite\AgentluoChat-Lite.exe"
Write-Host "resources are bundled under _internal\resources; runtime data is created next to the exe on first launch."
