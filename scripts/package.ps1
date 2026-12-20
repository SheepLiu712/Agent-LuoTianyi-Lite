param(
    [string]$Python = "C:\Users\Administrator\.conda\envs\agent\python.exe",
    [string]$Name = "AgentLuoLite",
    [switch]$Console
)

# 说明：本机未安装 PyInstaller，本脚本尚未经过真实冻结产物验证。
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

& $Python -m pip install pyinstaller
$mode = if ($Console) { "--console" } else { "--windowed" }
& $Python -m PyInstaller @mode --noconfirm --clean --onedir --name $Name `
    --add-data "assets;assets" `
    --collect-all PySide6 `
    --hidden-import "sounddevice" `
    --hidden-import "httpx" `
    --hidden-import "jinja2" `
    --hidden-import "websockets" `
    "luotianyi/__main__.py"

Write-Output "若打包成功，产物位于 dist\$Name\。请按 README 的打包验收清单在干净 Windows 环境验证。"

