<#
.SYNOPSIS
    用 PyInstaller 打包 OneDir（文件夹模式）LightPress：带 Windows 版本信息、关闭 UPX。
.DESCRIPTION
    输出目录：dist\LightPress\（内含 LightPress.exe 与 _internal\ 运行库和内嵌引擎）。
    - --onedir  ：文件夹模式，启动无需解压 35MB 到临时目录，启动更快。
    - --noupx   ：显式关闭 UPX 压缩（同时生成 upx=False 的 spec）。
    - --version-file packaging\version_info.txt ：写入文件版本、产品名称、版权与版本号。
.EXAMPLE
    .\build-onedir.ps1
.EXAMPLE
    .\build-onedir.ps1 -UseBuiltEngines -Python 'C:\Tools\Python314\python.exe'
#>
[CmdletBinding()]
param(
    [string]$Python = 'python',
    [switch]$UseBuiltEngines,
    [switch]$SkipSelftest
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
function Say($msg) { Write-Host $msg }

New-Item -ItemType Directory -Force -Path 'build' | Out-Null

if (-not $UseBuiltEngines) {
    Say '[1/4] 编译静态链接原生引擎（zfuse-core / zfuse-pack，原生文件名保持不变）'
    & gcc -O3 -flto=auto -mtune=alderlake -fno-strict-aliasing -Wall -Wextra -D_WIN32_WINNT=0x0601 -fstack-protector-strong -static '-Wl,--dynamicbase' '-Wl,--nxcompat' '-Wl,--high-entropy-va' -I 'src' -o 'build/zfuse-core.exe' 'src/zfuse-core.c' 'src/zfuse-gpu.c' 'src/zfuse-cm.c' -ld3d11 -ldxgi -ldxguid 'src/zfuse-bwt.c' 'src/zfuse-crypto.c' -lshell32 -lbcrypt
    if ($LASTEXITCODE -ne 0) { throw 'LightPress Core 原生引擎编译失败' }

    & gcc -O3 -Wall -Wextra -D_WIN32_WINNT=0x0601 -fstack-protector-strong -static '-Wl,--dynamicbase' '-Wl,--nxcompat' '-Wl,--high-entropy-va' -o 'build/zfuse-pack.exe' 'src/zfuse-pack.c' 'src/zfuse-crypto.c' -lshell32 -lbcrypt
    if ($LASTEXITCODE -ne 0) { throw 'LightPress Pack 原生引擎编译失败' }
} else {
    Say '[1/4] 使用已验证的 build 原生引擎（不重新编译）'
}

$objdump = (& gcc -print-prog-name=objdump | Select-Object -Last 1).Trim()
foreach ($exe in @('build/zfuse-core.exe', 'build/zfuse-pack.exe')) {
    if (-not (Test-Path $exe)) { throw "缺少引擎文件：$exe" }
    $deps = & $objdump -p $exe | Select-String 'DLL Name:' | ForEach-Object { ($_.Line -split 'DLL Name:')[-1].Trim().ToLower() }
    $badDeps = @($deps | Where-Object { $_ -match '^(libgcc|libssp|libwinpthread|libstdc)' })
    if ($badDeps.Count -gt 0) {
        throw "$exe 仍依赖 MinGW 运行库 DLL：$($badDeps -join ', ')"
    }
}

& $Python -c "from pathlib import Path; p=Path('gui/lightpress_gui.py'); compile(p.read_bytes(),str(p),'exec')"
if ($LASTEXITCODE -ne 0) { throw 'Python 语法检查失败' }

Say '[2/4] 用 PyInstaller OneDir 模式打包（关闭 UPX，写入版本信息）'
$core = (Resolve-Path 'build/zfuse-core.exe').Path
$pack = (Resolve-Path 'build/zfuse-pack.exe').Path
$versionFile = (Resolve-Path 'packaging/version_info.txt').Path
$oneDist = Join-Path $root 'dist'
$oneBuildRoot = Join-Path $root 'build/onedir'
$oneWork = Join-Path $oneBuildRoot 'work'
$oneSpecDir = Join-Path $oneBuildRoot 'spec'
New-Item -ItemType Directory -Force -Path $oneSpecDir | Out-Null

$icon = (Resolve-Path 'gui/assets/lp/logo.ico').Path
$iconPng = (Resolve-Path 'gui/assets/lp/logo-64.png').Path
$bgJpg = (Resolve-Path 'gui/assets/bg.jpg').Path
$lpDir = (Resolve-Path 'gui/assets/lp').Path
$adDir = (Resolve-Path 'gui/assets/ads').Path

$pyi = @(
    '--noconfirm', '--clean', '--onedir', '--windowed', '--noupx',
    '--name', 'LightPress',
    '--icon', $icon,
    '--version-file', $versionFile,
    '--add-data', "$iconPng;assets",
    '--add-data', "$bgJpg;assets",
    '--add-data', "$lpDir;assets/lp",
    '--add-data', "$adDir;assets/ads",
    '--add-binary', "$core;.",
    '--add-binary', "$pack;.",
    '--hidden-import', 'shell_integration',
    '--distpath', $oneDist,
    '--workpath', $oneWork,
    '--specpath', $oneSpecDir,
    (Join-Path $root 'gui/lightpress_gui.py')
)
$dropHookDll = Join-Path $root 'build/lp_drop_hook.dll'
if (-not (Test-Path $dropHookDll)) {
    & gcc -O2 -shared '-Wl,--subsystem,windows' '-Wl,--build-id=none' -s -o $dropHookDll (Join-Path $root 'shell_ext/lp_drop_hook.c') -lshell32 -luser32 -lkernel32
    if ($LASTEXITCODE -ne 0) { throw 'lp_drop_hook.dll 编译失败' }
}
$pyi += @('--add-data', "$dropHookDll;.")

$shellPayload = Join-Path $root 'shell_ext/payload'
if ((Test-Path (Join-Path $shellPayload 'lp_shell_ext.dll')) -and (Test-Path (Join-Path $shellPayload 'AppxManifest.xml'))) {
    $pyi += @('--add-data', "$shellPayload;shell_ext_payload")
} else {
    Say '[提示] 未找到 shell_ext/payload，右键菜单将使用经典注册表回退模式（可用 python scripts/build_shell_msix.py 生成一级菜单载荷）'
}
& $Python -m PyInstaller @pyi
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller OneDir 打包失败' }

$outDir = Join-Path $root 'dist/LightPress'
$outExe = Join-Path $outDir 'LightPress.exe'
if (-not (Test-Path $outExe)) { throw "未生成 OneDir 主程序：$outExe" }
if (Test-Path (Join-Path $root 'LICENSE')) {
    Copy-Item -LiteralPath (Join-Path $root 'LICENSE') -Destination (Join-Path $outDir 'LICENSE') -Force
}

Say '[3/4] 核对 OneDir 内嵌引擎与版本资源'
foreach ($pair in @(@('build/zfuse-core.exe', 'zfuse-core.exe'), @('build/zfuse-pack.exe', 'zfuse-pack.exe'))) {
    $h1 = (Get-FileHash $pair[0] -Algorithm SHA256).Hash
    $inner = Join-Path $outDir ('_internal/' + $pair[1])
    if (-not (Test-Path $inner)) { throw "OneDir _internal 中缺少引擎：$inner" }
    $h2 = (Get-FileHash $inner -Algorithm SHA256).Hash
    if ($h1 -ne $h2) { throw "OneDir 内嵌引擎哈希不一致：$($pair[1])" }
}

if (-not $SkipSelftest) {
    Say '[4/4] 拷贝 OneDir 目录到隔离临时位置独立运行 --selftest（验证目录整体可搬运）'
    $checkParent = Join-Path $env:TEMP ('lp_onedir_check_' + [guid]::NewGuid().ToString('N'))
    $checkDir = Join-Path $checkParent 'LightPress'
    New-Item -ItemType Directory -Force -Path $checkParent | Out-Null
    try {
        Copy-Item -LiteralPath $outDir -Destination $checkDir -Recurse -Force
        $checkExe = Join-Path $checkDir 'LightPress.exe'
        $p = Start-Process -FilePath $checkExe -ArgumentList '--selftest' -WorkingDirectory $checkParent -Wait -PassThru -WindowStyle Hidden
        # GUI 的 selftest 报告写在程序所在目录（HERE）
        $report = Join-Path $checkDir 'lightpress-selftest.txt'
        $okText = $false
        if (Test-Path $report) {
            $lines = @(Get-Content $report -Encoding UTF8 | ForEach-Object { $_.Trim() })
            $okText = ($lines -contains 'SELFTEST OK')
        }
        if ($p.ExitCode -ne 0 -or -not $okText) {
            if (Test-Path $report) { Get-Content $report -Encoding UTF8 | ForEach-Object { Say "    $_" } }
            throw "OneDir LightPress.exe 自检失败（退出码 $($p.ExitCode)）"
        }
    } finally {
        Remove-Item -LiteralPath $checkParent -Recurse -Force -ErrorAction SilentlyContinue
    }
} else {
    Say '[4/4] 跳过自检（-SkipSelftest）'
}

$hash = (Get-FileHash $outExe -Algorithm SHA256).Hash.ToLower()
Say "完成：OneDir 目录 $outDir"
Say "主程序：$outExe"
Say "SHA-256：$hash"
