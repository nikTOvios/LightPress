<div align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/gui/assets/lp/logo-rounded.png" alt="LightPress Logo" width="96">
  <h1>LightPress（轻压）</h1>
  <p><b>为文件树设计的现代 Windows 无损压缩器</b><br>原生增强引擎 · DirectCompute GPU 加速 · 兼容 ZIP / 7z</p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><img src="https://img.shields.io/github/v/release/nikTOvios/LightPress?color=2f7cf6&label=release" alt="Release"></a>
    <a href="https://github.com/nikTOvios/LightPress/releases"><img src="https://img.shields.io/github/downloads/nikTOvios/LightPress/total?color=brightgreen" alt="Downloads"></a>
    <a href="https://github.com/nikTOvios/LightPress/stargazers"><img src="https://img.shields.io/github/stars/nikTOvios/LightPress?style=social" alt="Stars"></a>
    <img src="https://img.shields.io/badge/platform-Windows%20x64-blue?logo=windows" alt="Platform">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  </p>
  <p>
    <b>简体中文</b> | <a href="README.en.md">English</a>
  </p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><b>下载安装包</b></a> ·
    <a href="reports/Silesia.md"><b>Silesia 基准报告</b></a> ·
    <a href="docs/engine-enhancements.md">增强编码说明</a> ·
    <a href="docs/gpu-acceleration.md">GPU 加速说明</a>
  </p>
</div>

---

## 界面预览

<p align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/docs/screenshot-main.png" alt="LightPress 主界面" width="860">
</p>

## 核心特性

- **多格式支持**：原生增强格式 `.zpg`、兼容格式 `.zp`、仅打包 `.pak`，同时支持标准 **ZIP** 与 **7z** 压缩和解压。
- **原生增强编码 + 双计算路径**：结合 LZ / SA-IS BWT、区间编码与上下文混合编码；支持 DirectCompute GPU 加速与纯 CPU 增强管线，无显卡或输入较小时自动回退。
- **出色的压缩比**：Silesia 全集默认 L5 档压缩比达 **4.8019∶1**（44,136,824 字节），高于 7-Zip `-mx5` 的 4.2732x。
- **安全加密**：原生加密采用 PBKDF2-HMAC-SHA256（600,000 轮）+ AES-256-CTR + 逐块 HMAC-SHA256 认证；口令经环境变量或安全管道传递，不写入命令行；ZIP 支持加密解压。
- **事务与路径安全**：压缩先写临时文件（`.lightpress-tmp-*`）完成后原子替换，失败不损坏原目标；解压拦截绝对路径、`..` 目录穿越和符号链接重解析点。
- **桌面体验**：中英双语切换、历史记录、最小化到系统托盘（桌面右下角不留悬浮条）、流畅窗口缩放、「关于」页 GitHub Star 入口。

## 基准测试（Silesia 全集）

测试语料为 Silesia 官方全集（12 个文件，共 **211,938,580** 字节），压缩比 = 原始体积 ÷ 归档体积。

**核心结论**：当前版本 **L5 压缩比 4.8019x**，比 7-Zip `-mx5`（4.2732x）高约 **12.37%**，比 `-mx9`（4.3530x）高约 **10.31%**。平时推荐使用 **L4**（4.7084x，GPU 压缩中位 3.95 s），追求速度可选 **L3**（1.81 s）。

| 压缩器 / 档位 | 输出体积（字节） | 压缩比 | 压缩耗时 | 解压耗时 |
|---|---:|---:|---:|---:|
| **LightPress L5（GPU）** | **44,136,824** | **4.8019x** | **5.046 s** | **3.343 s** |
| **LightPress L5（CPU）** | **44,137,408** | **4.8018x** | **4.733 s** | **3.414 s** |
| LightPress L4（GPU） | 45,013,318 | 4.7084x | 3.950 s | 3.212 s |
| LightPress L4（CPU） | 45,012,465 | 4.7084x | 3.482 s | 3.212 s |
| LightPress L3（GPU） | 54,061,128 | 3.9204x | 1.806 s | 0.635 s |
| LightPress L3（CPU） | 54,066,571 | 3.9200x | 1.444 s | 0.712 s |
| 7-Zip -mx1 | 59,126,555 | 3.5845x | 0.68 s | 0.21 s |
| 7-Zip -mx3 | 56,392,855 | 3.7583x | 2.84 s | 0.31 s |
| 7-Zip -mx5 | 49,597,393 | 4.2732x | 22.08 s | 0.95 s |
| 7-Zip -mx9 | 48,688,223 | 4.3530x | 48.47 s | 1.50 s |
| zstd -1 | 73,239,590 | 2.8938x | 0.59 s | — |
| zstd -3 | 66,481,073 | 3.1880x | 0.87 s | — |
| zstd -9 | 59,241,540 | 3.5775x | 3.51 s | — |
| zstd -19 | 52,910,409 | 4.0056x | 76.48 s | — |

> **数据口径与说明（重要）**
> - **LightPress 行**：全部为本版最新整目录实测数据（24 线程，3 轮取中位数，原生 `.zpg` 增强格式），已替换旧版数据。
> - **7-Zip 与 zstd 行**：按要求沿用历史测量数据（7-Zip 为 24 线程整目录测量；zstd 为 12 个文件逐文件合计、单线程测量，当时未记录解压耗时，故以 `—` 表示）。
> - 不同时间批次的耗时受机器负载影响存在波动，跨批次耗时仅供参考；**压缩比在同一语料上稳定可比**。LightPress 增强 `.zpg` 需用本版解压，分享给旧版用户请选择「兼容」模式生成 `.zp`。
> - 测试环境：Windows x64（24 线程）、MinGW-w64 GCC 15.2.0、7-Zip 26.06、zstd 1.5.7（具体硬件型号与驱动版本按隐私要求不公开）。
> - 完整三轮明细、CPU/GPU 对照、GPU 工作量统计与复测命令见 **[`reports/Silesia.md`](reports/Silesia.md)** 和 **[`reports/README.md`](reports/README.md)**；跨版本兼容性检查见 [`reports/Compatibility.json`](reports/Compatibility.json)（6 项全量 SHA-256 一致）。

## 下载与安装

前往 **[Releases 最新发布](https://github.com/nikTOvios/LightPress/releases/latest)** 下载：

| 文件 | 说明 |
|---|---|
| `LightPress-Setup-1.6.0.exe` | 图形安装向导：界面美化、无需管理员权限，默认安装到 `%LOCALAPPDATA%\Programs\LightPress` |
| `LightPress-Setup-1.6.0.exe.sha256` | 安装包 SHA-256 校验值 |
| `Silesia.md` / `Silesia.json` 等 | Silesia 基准报告与原始测量数据（也可直接在仓库 [`reports/`](reports/) 目录在线阅读） |

安装目录严格只释放 4 个文件：`LightPress.exe`、`uninstall.exe`、`LICENSE`、`使用说明.txt`，并创建桌面/开始菜单快捷方式。卸载可通过 Windows「设置 → 应用」或运行 `uninstall.exe`，只清理安装文件与快捷方式，保留你的个人设置与历史记录。

校验安装包完整性（PowerShell）：

~~~powershell
Get-FileHash .\LightPress-Setup-1.6.0.exe -Algorithm SHA256
# 期望值：ea8647665791c5200e2fa04e66f57afa1a505fe2884f065774fcab11d47f985e
~~~

## 快速上手

1. **压缩**：拖入文件或文件夹 → 右侧选择格式（ZPG / ZIP / 7Z / ZP / PAK）、后端（GPU / CPU / 兼容）和档位 → 点击「开始压缩」。需要加密时打开「加密密码」开关设置密码。
2. **解压**：在「解压」页选择归档，或直接双击关联打开；支持 `.zpg`、`.zp`、`.pak`、`.zip`、`.7z`。
3. **命令行自检**：在终端运行 `LightPress.exe --selftest`（无窗口自检，输出 `SELFTEST OK` 即通过）。
4. **原生引擎 CLI**（接口文件名保持兼容）：

~~~powershell
.\build\zfuse-core.exe c "<输入目录>" "<输出.zpg>" 24 5 --gpu
.\build\zfuse-core.exe d "<输出.zpg>" "<还原目录>"
~~~

> **格式与加密注意**：7z 当前不支持加密压缩（ZIP 支持密码处理）；加密密码丢失无法找回，重要资料请保留原件备份。

## 从源码构建与测试

环境要求：Windows x64、MinGW-w64 GCC（支持 `-static`）、Python 3.11+、`PyInstaller`、`Pillow`。

~~~powershell
# 单文件发行版（直接使用 build/ 已验证引擎，不重编 C，保证引擎字节不变）
.\build-single.ps1 -UseBuiltEngines
# 完整重新编译 C 引擎并打包单文件
.\build-single.ps1

# 运行测试（测试脚本集中在 tests/，不会在 build/ 留下日志或临时目录）
python .\tests\regress.py
python .\tests\test_gui_gpu.py

# 根据 reports/Silesia.json 重新生成 reports/Silesia.md
python .\tests\report.py
~~~

## 项目结构

| 路径 | 内容 |
|---|---|
| `gui/lightpress_gui.py`、`gui/assets/` | 图形界面源码与运行资源 |
| `src/`、`build/` | 原生 C 引擎源码与已验证引擎二进制（不含测试日志） |
| `build-single.ps1`、`build.ps1`、`packaging/` | 单文件 / zip 构建脚本与打包说明模板 |
| `tests/` | 回归测试、GPU 测试、基准脚本与报告生成器 |
| `reports/` | 基准报告、原始数据 JSON 与语料哈希清单 |
| `docs/` | 技术说明文档与界面截图 |

## 命名与兼容性说明

对外产品名为 **LightPress**。源码中少量保留的 `zfuse` 标识全部属于**原生引擎与加密协议兼容契约**（如 `zfuse-core.exe` 二进制接口名、`ZFUSE_PASS` 环境变量、`"zfuse-frame-v1"` 认证标签），改动它们会破坏已有加密归档的兼容性，因此予以保留。首次启动时旧版配置会无损迁移到 `%APPDATA%\LightPress`。

---

## 贡献与支持

欢迎提交 Issue、Pull Request 或改进建议。如果觉得项目有用，欢迎到 **[nikTOvios/LightPress](https://github.com/nikTOvios/LightPress)** 点亮一颗 Star！

## 许可证

本项目基于 [MIT](LICENSE) 许可证开源。
