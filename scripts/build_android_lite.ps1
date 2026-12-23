# 本机正式签名。私钥与 Windows 当前用户保护的密码均保存在用户目录，请妥善备份。
param([string]$Python = $env:LITE_BUILD_PYTHON)
$ErrorActionPreference = "Stop"
if ($env:OS -ne "Windows_NT") { throw "正式签名需要 Windows 当前用户的 DPAPI" }
if (!$Python) { $Python = (Get-Command python).Source }
$Python = (Get-Command $Python).Source
& $Python -c "import sys; sys.exit(sys.version_info[:2] != (3, 13))"
if ($LASTEXITCODE) { throw "请用 -Python 指定 Python 3.13 可执行文件" }
if (!$env:ANDROID_HOME) { throw "缺少 ANDROID_HOME" }
$tools = Join-Path $env:ANDROID_HOME "build-tools/36.0.0"
foreach ($tool in "apksigner.bat", "zipalign.exe", "aapt2.exe") {
    if (!(Test-Path -LiteralPath (Join-Path $tools $tool) -PathType Leaf)) { throw "缺少 $tools/$tool" }
}
$keytool = if ($env:JAVA_HOME) { Join-Path $env:JAVA_HOME "bin/keytool.exe" } else { (Get-Command keytool.exe).Source }
if (!(Test-Path -LiteralPath $keytool -PathType Leaf)) { throw "缺少 JDK 的 keytool.exe" }

$repo = Split-Path -Parent $PSScriptRoot
$signDir = Join-Path ([Environment]::GetFolderPath("UserProfile")) ".android/agentluo-lite"
$store = Join-Path $signDir "release.p12"
$passwordFile = Join-Path $signDir "password.dpapi"
$previous = @{}
foreach ($name in "LITE_VARIANT", "NODE_ENV", "LITE_BUILD_PYTHON", "LITE_SIGNING_STORE", "LITE_SIGNING_PASSWORD") {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, "Process")
}
Push-Location (Join-Path $repo "mobile")
try {
    $env:LITE_SIGNING_STORE = $null
    $env:LITE_SIGNING_PASSWORD = $null
    $env:LITE_VARIANT = "main"
    $env:NODE_ENV = "production"
    $env:LITE_BUILD_PYTHON = $Python
    if (!(Test-Path -LiteralPath "node_modules/.bin/expo.cmd")) {
        npm.cmd ci --include=dev --no-audit --no-fund
        if ($LASTEXITCODE) { throw "安装手机端依赖失败" }
    }
    npm.cmd run generate
    if ($LASTEXITCODE) { throw "生成 Android 工程失败" }
    Set-Location android

    # 只在首次生成。缺失一项时不覆盖残留文件，避免误换升级签名。
    New-Item -ItemType Directory -Force -Path $signDir | Out-Null
    $existing = Test-Path -LiteralPath $store -PathType Leaf
    if ($existing -ne (Test-Path -LiteralPath $passwordFile -PathType Leaf)) {
        throw "本机签名文件不完整，请先恢复 $signDir 中的原签名和密码文件"
    }
    if (!$existing) {
        $bytes = New-Object byte[] 32
        $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
        try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
        $password = ConvertTo-SecureString ([Convert]::ToBase64String($bytes)) -AsPlainText -Force
        [Array]::Clear($bytes, 0, $bytes.Length)
        # Windows 上不指定 -Key 时，ConvertFrom-SecureString 使用当前账户的 DPAPI。
        ConvertFrom-SecureString $password | Out-File -LiteralPath $passwordFile -Encoding ascii -NoClobber
    } else {
        $password = ConvertTo-SecureString (Get-Content -LiteralPath $passwordFile -Raw).Trim()
    }
    try {
        $env:LITE_SIGNING_PASSWORD = [Net.NetworkCredential]::new("", $password).Password
        if (!$existing) {
            & $keytool -genkeypair -keystore $store -storetype PKCS12 -alias agentluo-lite -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=AgentluoChat Lite" -storepass:env LITE_SIGNING_PASSWORD -noprompt
            if ($LASTEXITCODE) { throw "生成本机签名失败，请检查 $signDir" }
        }
        $certificate = & $keytool "-J-Duser.language=en" -list -v -keystore $store -alias agentluo-lite -storepass:env LITE_SIGNING_PASSWORD
        if ($LASTEXITCODE -or (($certificate -join "`n") -notmatch 'SHA256:\s*((?:[0-9a-f]{2}:){31}[0-9a-f]{2})')) {
            throw "无法读取本机正式证书指纹"
        }
        $fingerprint = $Matches[1].Replace(":", "")
        $env:LITE_SIGNING_STORE = $store
        ./gradlew.bat :app:assembleRelease "-PreactNativeArchitectures=arm64-v8a" --no-daemon --no-configuration-cache --max-workers=5 --console=plain
        if ($LASTEXITCODE) { throw "构建正式包失败" }
    } finally {
        $env:LITE_SIGNING_PASSWORD = $null
        $env:LITE_SIGNING_STORE = $null
        $password.Dispose()
    }

    $apk = "app/build/outputs/apk/release/app-release.apk"
    $signature = & "$tools/apksigner.bat" verify --print-certs $apk
    if ($LASTEXITCODE -or (($signature -join "`n") -notmatch "Signer #1 certificate SHA-256 digest: $fingerprint\b")) {
        throw "APK 签名验证失败或证书与本机正式签名不符"
    }
    $badging = & "$tools/aapt2.exe" dump badging $apk
    if ($LASTEXITCODE -or !($badging -match "^package: name='com\.sheepliu712\.agentluolite'") -or
        !($badging -match "^native-code:\s*'arm64-v8a'\s*$") -or ($badging -match "^application-debuggable")) {
        throw "APK 包名、处理器架构或调试标记不符合正式版要求"
    }
    & "$tools/zipalign.exe" -c -P 16 4 $apk
    if ($LASTEXITCODE) { throw "APK 文件对齐校验失败" }
    & $Python -X utf8 (Join-Path $PSScriptRoot "check_android_probe.py") $apk
    if ($LASTEXITCODE) { throw "原生库加载段检查失败" }
    $dest = Join-Path $repo "dist"
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $out = Join-Path $dest "AgentluoChat-Lite-Android-arm64-v8a.apk"
    Copy-Item -LiteralPath $apk -Destination $out -Force
    $hash = Get-FileHash -Algorithm SHA256 -LiteralPath $out
    "$($hash.Hash.ToLowerInvariant())  $(Split-Path -Leaf $out)" | Set-Content -LiteralPath "$out.sha256" -Encoding ascii
    Write-Host "正式证书 SHA256 $fingerprint"
    $hash
} finally {
    Pop-Location
    foreach ($name in $previous.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], "Process")
    }
}
