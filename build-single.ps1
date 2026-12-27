<#
.SYNOPSIS
    构建单文件版 zfuse.exe：图形界面 + zfuse-core + zfuse-pack 全部内嵌进一个 exe，不生成 zip。

.DESCRIPTION
    先静态编译两个引擎并审计 DLL 导入表，再用 PyInstaller --onefile --add-binary
    把两个引擎塞进 GUI 可执行文件。运行时 PyInstaller 把引擎解到 sys._MEIPASS，
    gui/zfuse_gui.py 的 find_exe() 会优先使用内嵌版本。

.EXAMPLE
    .\build-single.ps1
.EXAMPLE
    .\build-single.ps1 -Python 'C:\Users\me\AppData\Local\Programs\Python\Python314\python.exe'
#>
[CmdletBinding()]
param(
    [string]$Python = 'python'
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root
function Say($msg) { Write-Host $msg }

New-Item -ItemType Directory -Force -Path 'build' | Out-Null

Say '[1/3] 编译静态链接的 zfuse-core / zfuse-pack'
& gcc -O3 -Wall -Wextra -D_WIN32_WINNT=0x0601 -fstack-protector-strong -static '-Wl,--dynamicbase' '-Wl,--nxcompat' '-Wl,--high-entropy-va' -I 'src' -o 'build/zfuse-core.exe' 'src/zfuse-core.c' 'src/zfuse-bwt.c' 'src/zfuse-crypto.c' -lshell32 -lbcrypt
if ($LASTEXITCODE -ne 0) { throw 'zfuse-core 编译失败' }

& gcc -O3 -Wall -Wextra -D_WIN32_WINNT=0x0601 -fstack-protector-strong -static '-Wl,--dynamicbase' '-Wl,--nxcompat' '-Wl,--high-entropy-va' -o 'build/zfuse-pack.exe' 'src/zfuse-pack.c' 'src/zfuse-crypto.c' -lshell32 -lbcrypt
if ($LASTEXITCODE -ne 0) { throw 'zfuse-pack 编译失败' }

$objdump = (& gcc -print-prog-name=objdump | Select-Object -Last 1).Trim()
foreach ($exe in @('build/zfuse-core.exe', 'build/zfuse-pack.exe')) {
    $deps = & $objdump -p $exe | Select-String 'DLL Name:' | ForEach-Object { ($_.Line -split 'DLL Name:')[-1].Trim().ToLower() }
    $badDeps = @($deps | Where-Object { $_ -match '^(libgcc|libssp|libwinpthread|libstdc)' })
    if ($badDeps.Count -gt 0) {
        throw "$exe 仍依赖 MinGW 运行库 DLL：$($badDeps -join ', ')（-static 静态链接失败）"
    }
}

& $Python -m py_compile 'gui/zfuse_gui.py'
if ($LASTEXITCODE -ne 0) { throw 'Python 语法检查失败' }

Say '[2/3] 用 PyInstaller 生成单文件 zfuse.exe'
$core = (Resolve-Path 'build/zfuse-core.exe').Path
$pack = (Resolve-Path 'build/zfuse-pack.exe').Path
$singleDist = Join-Path $root 'build/single'
$singleWork = Join-Path $root 'build/single-work'
$singleSpec = Join-Path $root 'build/single'
$pyi = @('--noconfirm', '--onefile', '--windowed', '--name', 'zfuse',
         '--add-binary', "$core;.",
         '--add-binary', "$pack;.",
         '--distpath', $singleDist,
         '--workpath', $singleWork,
         '--specpath', $singleSpec,
         (Join-Path $root 'gui/zfuse_gui.py'))
& $Python -m PyInstaller @pyi
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 失败' }

$outDir = Join-Path $root 'dist'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null
$outExe = Join-Path $outDir 'zfuse.exe'
Copy-Item (Join-Path $singleDist 'zfuse.exe') $outExe -Force

Say '[3/3] 在空目录里运行单文件自检'
$checkDir = Join-Path $root 'build/single-check'
if (Test-Path $checkDir) { Remove-Item -Recurse -Force $checkDir }
New-Item -ItemType Directory -Force -Path $checkDir | Out-Null
$checkExe = Join-Path $checkDir 'zfuse.exe'
Copy-Item $outExe $checkExe
$p = Start-Process -FilePath $checkExe -ArgumentList '--selftest' -WorkingDirectory $checkDir -Wait -PassThru -WindowStyle Hidden
$report = Join-Path $checkDir 'zfuse-gui-selftest.txt'
if ($p.ExitCode -ne 0 -or -not (Test-Path $report) -or -not (Select-String -Path $report -Pattern '^SELFTEST OK$' -Quiet)) {
    if (Test-Path $report) { Get-Content $report -Encoding UTF8 | ForEach-Object { Say "    $_" } }
    throw '单文件 exe 自检失败'
}
$hash = (Get-FileHash $outExe -Algorithm SHA256).Hash.ToLower()
$size = (Get-Item $outExe).Length
[System.IO.File]::WriteAllText("$outExe.sha256", "$hash  zfuse.exe`n", [System.Text.UTF8Encoding]::new($false))
Say "完成：$outExe ($size bytes)"
Say "SHA-256：$hash"