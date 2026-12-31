<div align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/gui/assets/lp/logo-rounded.png" alt="LightPress Logo" width="96">
  <h1>LightPress（轻压）</h1>
  <p><b>跨平台现代无损压缩工具</b><br>自研增强引擎 · Windows DirectCompute GPU 加速 · macOS / Linux / Windows 互通 · 兼容 ZIP / 7z</p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><img src="https://img.shields.io/github/v/release/nikTOvios/LightPress?color=2f7cf6&label=release" alt="Release"></a>
    <a href="https://github.com/nikTOvios/LightPress/releases"><img src="https://img.shields.io/github/downloads/nikTOvios/LightPress/total?color=brightgreen" alt="Downloads"></a>
    <a href="https://github.com/nikTOvios/LightPress/stargazers"><img src="https://img.shields.io/github/stars/nikTOvios/LightPress?style=social" alt="Stars"></a>
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-blue" alt="Platform">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  </p>
  <p>
    <b>简体中文</b> | <a href="README.en.md">English</a>
  </p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><b>下载最新版 1.8.0</b></a> ·
    <a href="reports/1.8/Corpora.md"><b>1.8 语料基准报告</b></a> ·
    <a href="docs/README-cross-platform.md">跨平台说明</a> ·
    <a href="docs/engine-enhancements.md">增强编码说明</a> ·
    <a href="docs/gpu-acceleration.md">GPU 加速说明</a>
  </p>
</div>

---

## 1.8.0 更新亮点

- **压缩比与速度再提升**：Silesia 全集 L5 压缩比由 1.6 的 **4.8019x** 提升至 **5.0682x**（归档由 44.14 MB 降到 **41,817,279 字节**，缩小约 **5.26%**）；CPU 压缩吞吐较 1.6 提升约 **10.8%**（Silesia L4 压缩吞吐提升 **25.9%**）。引入了紧凑 SA-IS 后缀排序（内存复用加速 BWT）、ZBW4 上下文混合模型与自适应记录宽度/二维预测编码。
- **小文件夹与大语料更快**：≤8 MiB 多文件输入在 L4/L5 按文件边界智能分组并行，Canterbury、Calgary 小语料 L5 压缩提速 **70% / 47%**（见下方五语料实测表）。
- **支持旧版解压开关**：设置中可开启「让 1.6 版也能解压 ZPG」（或命令行 `--v16`），方便分享给仍在使用 1.6 的朋友。
- **新增 macOS 与 Linux 原生支持（三平台私有格式互通）**：私有增强格式 `.zpg` / `.zp` / `.pak` 与加密归档在 Windows、macOS（Apple Silicon / Intel）和 Linux 之间可互相压缩与解压；Windows 保留 DirectCompute GPU 加速，Mac/Linux 走同一套 CPU 增强管线。
- **多格式与桌面体验**：`.zpg` / `.zp` / `.pak` 与标准 **ZIP**（支持密码解压、UTF-8/GBK 文件名识别）和 **7z**；美化图形安装向导、最小化到系统托盘、流畅窗口缩放、圆角高清图标。

## 界面预览

<p align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/docs/assets/screenshots/screenshot-main.png" alt="LightPress 1.8.0 主界面" width="860">
</p>

## 核心特性

- **多格式支持**：原生增强格式 `.zpg`、兼容格式 `.zp`、仅打包 `.pak`，同时支持标准 **ZIP** 与 **7z** 压缩和解压。
- **原生增强编码 + 双计算路径**：结合 LZ / SA-IS BWT / ZBW4 上下文混合编码；Windows 支持 DirectCompute GPU 加速与纯 CPU 增强管线，macOS/Linux 使用同一增强 CPU 管线。
- **跨平台原生格式互通**：Windows（含 GPU 稀疏差分块和 AES 加密归档）与 macOS / Linux 互相压缩解压已通过实测。
- **安全加密**：原生加密采用 PBKDF2-HMAC-SHA256（600,000 轮）+ AES-256-CTR + 逐块 HMAC-SHA256 认证；口令经环境变量或加密管道传递，不写入命令行。
- **事务与路径安全**：压缩先写临时文件完成后原子替换，失败不损坏原目标；解压拦截绝对路径、`..` 目录穿越、符号链接/重解析点及恶意文件名。
- **隐私保护**：界面与报告不暴露显卡型号、CPU 型号与个人目录；口令不写入配置文件或日志。

## 基准测试

### Silesia 全集对照（211,938,580 字节，整目录压缩）

**核心结论**：当前 1.8.0 的 **L5 压缩比为 5.0682x**，比 7-Zip `-mx5`（4.2732x）高约 **18.60%**，比 `-mx9`（4.3530x）高约 **16.43%**。同时 L5 的 CPU 与 GPU 归档**逐字节相同**（41,817,279 字节）。

| 压缩器 / 档位 | 输出体积（字节） | 压缩比 | 压缩耗时 | 解压耗时 |
|---|---:|---:|---:|---:|
| **LightPress L5（GPU）** | **41,817,279** | **5.0682x** | **4.245 s** | **4.091 s** |
| **LightPress L5（CPU）** | **41,817,279** | **5.0682x** | **3.826 s** | **4.048 s** |
| LightPress L4（GPU） | 43,788,538 | 4.8400x | 2.811 s | 2.588 s |
| LightPress L4（CPU） | 43,797,006 | 4.8391x | 2.564 s | 2.627 s |
| 7-Zip -mx1 | 59,126,555 | 3.5845x | 0.68 s | 0.21 s |
| 7-Zip -mx3 | 56,392,855 | 3.7583x | 2.84 s | 0.31 s |
| 7-Zip -mx5 | 49,597,393 | 4.2732x | 22.08 s | 0.95 s |
| 7-Zip -mx9 | 48,688,223 | 4.3530x | 48.47 s | 1.50 s |
| zstd -1 | 73,239,590 | 2.8938x | 0.59 s | — |
| zstd -3 | 66,481,073 | 3.1880x | 0.87 s | — |
| zstd -9 | 59,241,540 | 3.5775x | 3.51 s | — |
| zstd -19 | 52,910,409 | 4.0056x | 76.48 s | — |

### 1.8.0 五语料 L5 实测（三轮中位数，24 线程，CPU L5）

| 语料 | 1.8.0 归档字节 | 压缩比 | 压缩耗时 | 解压耗时 | 压缩吞吐（MiB/s） |
|---|---:|---:|---:|---:|---:|
| Canterbury | 436,104 | 6.4452x | 0.187 s | 0.234 s | 14.3 |
| Calgary | 720,729 | 4.3590x | 0.257 s | 0.356 s | 11.7 |
| enwik8 | 23,841,820 | 4.1943x | 2.390 s | 2.302 s | 39.9 |
| enwik9 | 208,320,393 | 4.8003x | 18.978 s | 10.546 s | 50.3 |
| Silesia | 41,817,279 | 5.0682x | 3.847 s | 4.356 s | 52.5 |

> **数据口径与说明（重要）**
> - **LightPress 行**：均为本版最新整目录实测数据（原生 `.zpg` 增强格式，24 线程请求，三轮取中位数），已替换 1.6 旧行。Silesia 对照表中 L5 归档在 1.7/1.8 间逐字节一致（见 `Corpora-1.8` 报告验证），压缩比与速度来自配对基准；完整三轮明细与交叉验证见 [`reports/`](reports/)。
> - **7-Zip 与 zstd 行**：沿用历史测量数据（7-Zip 为 24 线程整目录测量；zstd 为 12 个文件逐文件合计、单线程测量，当时未记录解压耗时，故以 `—` 表示）。跨批次耗时受机器负载影响，**压缩比在同一语料上稳定可比**。
> - 测试环境：Windows x64（24 线程）、MinGW-w64 GCC 15.2.0（具体 CPU / 显卡型号、驱动版本与内存容量按隐私要求隐去）。
> - L3 等其余档位未在本次发布基准中重测，故不列未实测数值；完整多语料原始数据见 [`reports/1.8/Corpora.md`](reports/1.8/Corpora.md) 与 [`reports/README.md`](reports/README.md)。

## 下载与安装（v1.8.0）

前往 **[Releases 最新发布](https://github.com/nikTOvios/LightPress/releases/latest)** 下载：

| 文件 | 适用平台与说明 |
|---|---|
| `LightPress-Setup-1.8.0.exe` | **Windows 64 位推荐**：美化图形安装向导，免管理员权限，安装目录仅 4 个干净文件 |
| `LightPress-Setup-1.8.0.exe.sha256` | Windows 安装包 SHA-256 校验文件 |
| `LightPress-1.8.0-windows-x86_64.exe` | **Windows 绿色单文件版**：免安装直接运行（内嵌引擎） |
| `LightPress-1.8.0-macos-arm64.app.zip` | **macOS Apple 芯片**（M1 / M2 / M3 / M4 等）；首次请右键「打开」 |
| `LightPress-1.8.0-macos-x86_64.app.zip` | **macOS Intel 处理器**版；首次请右键「打开」 |
| `LightPress-1.8.0-linux-x86_64.tar.gz` | **Linux x86_64**（Ubuntu 22.04+/Debian 12+ 等）；解压后运行 `bash install.sh` |
| `Silesia-1.7.json`、`Corpora-1.8.md` 等 | 原始基准数据与报告（也可直接在仓库 [`reports/`](reports/) 在线阅读） |

**各平台安装要点**：
- **Windows**：安装目录仅释放 `LightPress.exe`、`uninstall.exe`、`LICENSE`、`使用说明.txt` 四个文件；可通过系统设置或 `uninstall.exe` 卸载，保留个人设置与历史记录。
- **macOS**：解压得到 `LightPress.app`，首次运行请 **右键 →「打开」**（未使用付费 Apple 开发者证书公证，ad-hoc 签名，右键打开一次后可直接双击）。Mac 版使用系统原生窗口标题栏与 Dock 最小化。
- **Linux**：解压后执行 `bash LightPress/install.sh` 免 root 安装到 `~/.local/opt/LightPress` 并注册应用菜单图标。ZIP / 7z 功能依赖系统 `libarchive`（如 Ubuntu 缺库可 `sudo apt-get install libarchive13`）。详见 [`docs/README-cross-platform.md`](docs/README-cross-platform.md)。

校验安装包完整性（PowerShell）：

~~~powershell
Get-FileHash .\LightPress-Setup-1.8.0.exe -Algorithm SHA256
# 期望值：
# f1a2350697e8ab9ba72d94b75236857f30a6dc82bfdb55b7a71becbddcf83d49
~~~

## 快速上手

1. **压缩**：拖入文件或文件夹 → 右侧选择格式（ZPG / ZP / PAK / ZIP / 7Z）、后端（GPU / CPU / 兼容）和档位 → 点击「开始压缩」。需要加密时打开「加密密码」开关设置密码。
2. **发给 1.6 老版本用户**：默认增强 ZPG（尤其 L4/L5 新编码块）请让对方升级 1.8，或在「设置 → 压缩」开启 **「让 1.6 版也能解压 ZPG」**（或选择 ZP 兼容格式）。
3. **解压**：在「解压」页选择归档；支持 `.zpg`、`.zp`、`.pak`、`.zip`、`.7z`。
4. **自检**：终端运行 `LightPress.exe --selftest`（输出 `SELFTEST OK` 即通过）。

> **注意**：7z 暂不支持加密压缩（ZIP 支持密码处理）；加密密码丢失无法找回，重要资料请保留原件备份。

## 从源码构建与测试

### Windows
环境：Windows x64、MinGW-w64 GCC（支持 `-static`）、Python 3.11+、`PyInstaller`、`Pillow`。

~~~powershell
.\build-single.ps1                  # 编译 C 引擎（静态链接并审计 DLL 导入）+ 打包单文件 dist/LightPress.exe
python .\tests\regress.py          # 全量引擎/加密/安全/事务回归测试
~~~

### macOS / Linux
环境：Linux 需 `gcc`、Python 3 + `python3-tk`、`libarchive13`；macOS 需 Xcode Command Line Tools（`clang`）与 Python 3（含 tkinter）。

~~~bash
python3 scripts/build_posix.py       # 编译原生引擎并运行加密 FIPS 向量自检
python3 scripts/package_posix.py     # 打包 GUI（Mac 生成 LightPress.app.zip，Linux 生成 .tar.gz）
python3 tests/regress.py             # 跨平台回归测试
python3 tests/test_zip7z_posix.py    # ZIP / 7z 压缩解压与路径安全测试
~~~

## 项目结构

| 路径 | 内容 |
|---|---|
| `gui/lightpress_gui.py`、`gui/assets/` | 图形界面源码与运行资源（含图标与广告素材） |
| `src/` | 原生 C 引擎源码（Windows 与 POSIX 兼容层 `posix_compat.*`、`lp_simd.h`、`zfuse-gpu-posix.c`、`third_party/sse2neon.h`） |
| `build-single.ps1`、`build.ps1` | Windows 引擎编译与 PyInstaller 单文件打包脚本 |
| `scripts/` | Linux / macOS 引擎构建、GUI 打包与 Linux 安装脚本 |
| `tests/` | 跨平台回归测试、互读测试与基准脚本 |
| `reports/` | 基准报告、原始数据 JSON 与语料 SHA-256 清单 |
| `docs/` | 增强编码、GPU、跨平台与项目结构说明文档及界面截图 |

## 命名与兼容性说明

对外产品名为 **LightPress**。源码中少量保留的 `zfuse` 标识属于**原生引擎与加密协议兼容契约**（如 `zfuse-core` 引擎接口文件名、`ZFUSE_PASS` 环境变量、`"zfuse-frame-v1"` 认证标签），改动它们会破坏已有加密归档兼容性，因此保留。Windows 设置保存在 `%APPDATA%\LightPress`，macOS 在 `~/Library/Application Support/LightPress`，Linux 在 `~/.config/LightPress`。

---

## 贡献与支持

欢迎提交 Issue、Pull Request 或改进建议。如果觉得项目有用，欢迎到 **[nikTOvios/LightPress](https://github.com/nikTOvios/LightPress)** 点亮一颗 Star！

## 许可证

本项目基于 [MIT](LICENSE) 许可证开源。
