# AgentHub 桌面版一键打包脚本（所有缓存、临时文件、构建产物均限定在项目工作区内）
# 用法：powershell -ExecutionPolicy Bypass -File desktop\build_exe.ps1
[CmdletBinding()]
param(
    [switch]$SkipCopyRelease,
    [string]$DistPath = ""
)

$ErrorActionPreference = 'Stop'
$DesktopDir = $PSScriptRoot
$ProjectRoot = Split-Path -Parent $DesktopDir
$BuildDir = Join-Path $DesktopDir 'build'
$VenvDir = Join-Path $BuildDir 'venv'
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
$TmpDir = Join-Path $BuildDir 'tmp_build'
$CacheDir = Join-Path $BuildDir 'pip-cache'
$PyiCacheDir = Join-Path $BuildDir 'pyinstaller-cache'

foreach ($d in @($BuildDir, $TmpDir, $CacheDir, $PyiCacheDir)) {
    if (-not (Test-Path -LiteralPath $d)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
}

# 把所有运行期缓存与临时目录锁在工作区内，避免向 C 盘散落缓存文件
$env:TEMP = $TmpDir
$env:TMP = $TmpDir
$env:PIP_CACHE_DIR = $CacheDir
$env:PYINSTALLER_CONFIG_DIR = $PyiCacheDir
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'

# 1. 准备虚拟环境（默认优先 Python 3.11，保证 Win10/Win11 广泛兼容）
if (-not (Test-Path -LiteralPath $VenvPy)) {
    Write-Host '[1/4] 未检测到构建虚拟环境，正在创建 desktop\build\venv ...'
    $pyLauncher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        & py.exe -3.11 -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { & py.exe -3 -m venv $VenvDir }
    } else {
        & python -m venv $VenvDir
    }
    if ($LASTEXITCODE -ne 0) { throw '创建虚拟环境失败，请先安装 Python 3.11 x64。' }
} else {
    Write-Host '[1/4] 使用已有虚拟环境 desktop\build\venv'
}

Write-Host '[2/4] 核对/安装锁定依赖 requirements-build.txt ...'
& $VenvPy -m pip install --disable-pip-version-check -r (Join-Path $DesktopDir 'requirements-build.txt')
if ($LASTEXITCODE -ne 0) { throw '依赖安装失败，请检查网络或代理设置。' }

Write-Host '[3/4] 执行 PyInstaller 单文件打包（AgentHub.spec）...'
$EffectiveDistDir = if ($DistPath) { $DistPath } else { Join-Path $DesktopDir 'dist' }
if (-not (Test-Path -LiteralPath $EffectiveDistDir)) {
    New-Item -ItemType Directory -Path $EffectiveDistDir -Force | Out-Null
}
Push-Location $DesktopDir
try {
    & $VenvPy -m PyInstaller --noconfirm --clean --distpath $EffectiveDistDir AgentHub.spec
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败，退出码 $LASTEXITCODE" }
} finally {
    Pop-Location
}

$DistExe = Join-Path $EffectiveDistDir 'AgentHub.exe'
if (-not (Test-Path -LiteralPath $DistExe)) { throw "未找到打包产物：$DistExe" }

if (-not $SkipCopyRelease) {
    Write-Host '[4/4] 复制成品到 release\AgentHub.exe 并生成 SHA256 校验文件 ...'
    $ReleaseDir = Join-Path $ProjectRoot 'release'
    if (-not (Test-Path -LiteralPath $ReleaseDir)) {
        New-Item -ItemType Directory -Path $ReleaseDir -Force | Out-Null
    }
    $ReleaseExe = Join-Path $ReleaseDir 'AgentHub.exe'
    Copy-Item -LiteralPath $DistExe -Destination $ReleaseExe -Force
    $hash = (Get-FileHash -LiteralPath $ReleaseExe -Algorithm SHA256).Hash.ToLower()
    "$hash  AgentHub.exe" | Set-Content -LiteralPath (Join-Path $ReleaseDir 'SHA256SUMS-PC.txt') -Encoding ASCII
    Write-Host "完成：$ReleaseExe"
    Write-Host "大小：$([math]::Round((Get-Item -LiteralPath $ReleaseExe).Length / 1MB, 2)) MB  SHA256：$hash"
} else {
    Write-Host "完成：$DistExe（已按参数跳过复制到 release）"
}
