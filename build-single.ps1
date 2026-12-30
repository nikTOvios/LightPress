<#
.SYNOPSIS
    构建单文件版 LightPress.exe：图形界面 + LightPress Core / LightPress Pack 原生引擎（接口文件名 zfuse-core.exe / zfuse-pack.exe）全部内嵌进一个 exe，不生成 zip。

.DESCRIPTION
    先静态编译两个引擎并审计 DLL 导入表，再用 PyInstaller --onefile --add-binary
    把两个引擎塞进 GUI 可执行文件。运行时 PyInstaller 把引擎解到 sys._MEIPASS，
    gui/lightpress_gui.py 的 find_exe() 会优先使用内嵌版本。

.EXAMPLE
    .\build-single.ps1
.EXAMPLE
    .\build-single.ps1 -Python 'C:\Tools\Python314\python.exe'
#>
[CmdletBinding()]
param(
    [string]$Python = 'python',
    [switch]$UseBuiltEngines,
    [switch]$SilesiaOnly
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
function Say($msg) { Write-Host $msg }

New-Item -ItemType Directory -Force -Path 'build' | Out-Null

if (-not $UseBuiltEngines) {
Say '[1/3] 编译静态链接的 LightPress Core / LightPress Pack（原生引擎文件名保持兼容）'
& gcc -O3 -flto=auto -mtune=alderlake -fno-strict-aliasing -Wall -Wextra -D_WIN32_WINNT=0x0601 -fstack-protector-strong -static '-Wl,--dynamicbase' '-Wl,--nxcompat' '-Wl,--high-entropy-va' -I 'src' -o 'build/zfuse-core.exe' 'src/zfuse-core.c' 'src/zfuse-gpu.c' 'src/zfuse-cm.c' -ld3d11 -ldxgi -ldxguid 'src/zfuse-bwt.c' 'src/zfuse-crypto.c' -lshell32 -lbcrypt
if ($LASTEXITCODE -ne 0) { throw 'LightPress Core 原生引擎编译失败' }

& gcc -O3 -Wall -Wextra -D_WIN32_WINNT=0x0601 -fstack-protector-strong -static '-Wl,--dynamicbase' '-Wl,--nxcompat' '-Wl,--high-entropy-va' -o 'build/zfuse-pack.exe' 'src/zfuse-pack.c' 'src/zfuse-crypto.c' -lshell32 -lbcrypt
if ($LASTEXITCODE -ne 0) { throw 'LightPress Pack 原生引擎编译失败' }

} else {
    Say '[1/3] 直接打包已验证的 build 引擎'
}
$objdump = (& gcc -print-prog-name=objdump | Select-Object -Last 1).Trim()
foreach ($exe in @('build/zfuse-core.exe', 'build/zfuse-pack.exe')) {
    $deps = & $objdump -p $exe | Select-String 'DLL Name:' | ForEach-Object { ($_.Line -split 'DLL Name:')[-1].Trim().ToLower() }
    $badDeps = @($deps | Where-Object { $_ -match '^(libgcc|libssp|libwinpthread|libstdc)' })
    if ($badDeps.Count -gt 0) {
        throw "$exe 仍依赖 MinGW 运行库 DLL：$($badDeps -join ', ')（-static 静态链接失败）"
    }
}

& $Python -c "from pathlib import Path; p=Path('gui/lightpress_gui.py'); compile(p.read_bytes(),str(p),'exec')"
if ($LASTEXITCODE -ne 0) { throw 'Python 语法检查失败' }

Say '[2/3] 用 PyInstaller 生成单文件 LightPress.exe'
$core = (Resolve-Path 'build/zfuse-core.exe').Path
$pack = (Resolve-Path 'build/zfuse-pack.exe').Path
$singleDist = Join-Path $root 'build/single'
$singleWork = Join-Path $root ('build/single-work-' + [guid]::NewGuid().ToString('N'))
$singleSpec = Join-Path $root 'build/single'
$icon = (Resolve-Path 'gui/assets/lp/logo.ico').Path
$iconPng = (Resolve-Path 'gui/assets/lp/logo-64.png').Path
$bgJpg = (Resolve-Path 'gui/assets/bg.jpg').Path
$lpDir = (Resolve-Path 'gui/assets/lp').Path
$adDir = (Resolve-Path 'gui/assets/ads').Path
$pyi = @('--noconfirm', '--onefile', '--windowed', '--name', 'LightPress',
         '--icon', $icon,
         '--add-data', "$iconPng;assets",
         '--add-data', "$bgJpg;assets",
         '--add-data', "$lpDir;assets/lp",
         '--add-data', "$adDir;assets/ads",
         '--add-binary', "$core;.",
         '--add-binary', "$pack;.",
         '--distpath', $singleDist,
         '--workpath', $singleWork,
         '--specpath', $singleSpec,
         (Join-Path $root 'gui/lightpress_gui.py'))
& $Python -m PyInstaller @pyi
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 失败' }

$outDir = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$outExe = Join-Path $outDir 'LightPress.exe'
Copy-Item (Join-Path $singleDist 'LightPress.exe') $outExe -Force

Say '[3/3] 核对内嵌引擎'
& $Python -c "from pathlib import Path; from PyInstaller.archive.readers import CArchiveReader; import sys; r = CArchiveReader(sys.argv[1]); sys.exit(0 if all(r.extract(Path(f).name) == Path(f).read_bytes() for f in sys.argv[2:]) else 1)" $outExe $core $pack
if ($LASTEXITCODE -ne 0) { throw '内嵌引擎和本次构建不一致' }
if (-not $SilesiaOnly) {
$checkDir = Join-Path $root ('build/single-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $checkDir | Out-Null
$checkExe = Join-Path $checkDir 'LightPress.exe'
Copy-Item $outExe $checkExe
$p = Start-Process -FilePath $checkExe -ArgumentList '--selftest' -WorkingDirectory $checkDir -Wait -PassThru -WindowStyle Hidden
$report = Join-Path $checkDir 'lightpress-selftest.txt'
if ($p.ExitCode -ne 0 -or -not (Test-Path $report) -or -not (Select-String -Path $report -Pattern '^SELFTEST OK$' -Quiet)) {
    if (Test-Path $report) { Get-Content $report -Encoding UTF8 | ForEach-Object { Say "    $_" } }
    throw '单文件 exe 自检失败'
}
} else {
    Say 'Silesia-only build（跳过合成数据自测）。完整语料复测请运行 tests/bench_silesia_gpu.py。'
}
$hash = (Get-FileHash $outExe -Algorithm SHA256).Hash.ToLower()
$size = (Get-Item $outExe).Length
[System.IO.File]::WriteAllText("$outExe.sha256", "$hash  LightPress.exe`n", [System.Text.UTF8Encoding]::new($false))
Say "完成：$outExe ($size bytes)"
Say "SHA-256：$hash"