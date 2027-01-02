<div align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/gui/assets/lp/logo-rounded.png" alt="LightPress Logo" width="96">
  <h1>LightPress（轻压）</h1>
  <p><b>跨平台现代无损压缩工具</b><br>自研增强引擎 · DirectCompute GPU 加速（Windows）· 兼容 ZIP / 7z · 三平台私有格式互通</p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><img src="https://img.shields.io/github/v/release/nikTOvios/LightPress?color=2f7cf6&label=release" alt="Release"></a>
    <a href="https://github.com/nikTOvios/LightPress/releases"><img src="https://img.shields.io/github/downloads/nikTOvios/LightPress/total?color=brightgreen" alt="Downloads"></a>
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-blue" alt="Platform">
    <a href="https://github.com/nikTOvios/LightPress/actions/workflows/ci.yml"><img src="https://github.com/nikTOvios/LightPress/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  </p>
  <p><b>简体中文</b> | <a href="README.en.md">English</a></p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><b>下载最新安装包（Windows 1.9.1）</b></a> ·
    <a href="reports/Corpora-1.9.md"><b>1.9 完整基准报告</b></a> ·
    <a href="docs/LightPress-1.9-Benchmark.pdf"><b>PDF 性能报告</b></a>
  </p>
</div>

---

## 1.9.1 最新修复（2027-01-02）

- **修复拖入文件崩溃**：改用纯 C 原生拖放钩子接收文件列表，杜绝 Python 3.14 下原生消息回调引发的 GIL 崩溃退出。
- **修复进度条不动**：进度环、百分比与进度条实时刷新，并在 GPU 集中写出、解压前置读取等阶段平滑推进。
- **修复弹窗乱码与文件夹解压散开**：确认/覆盖弹窗长路径自动折行不重叠；多顶层条目压缩包解压自动套顶层文件夹。
- **更好用的压缩设置**：新增「输出位置」选择（可自定义保存目录）；默认不再自动弹出资源管理器窗口；解压页列表增加磁盘缓存（重复打开秒显）；广告关闭一次后不再弹出。原生压缩引擎与 1.9.0 完全一致（压缩比与归档格式不变）。

## 1.9.0 更新亮点

- **引擎核心升级**：后缀排序深层递归分桶捷径；全新 **ZBW5** 逆 BWT（每块多记录 7 个行号，解压时八路查表交替还原数据，旧 ZBW1–ZBW4 块照常解码）；上下文混合模型新增文本 / 普通二进制 / 定长对齐记录三条预测路径，长匹配切换阈值优化至 64 字节。
- **速度体积双优**：在五套完整标准语料上，L5 默认增强归档体积**全部小于 1.8**，压缩与解压中位耗时也**全部更短**（四组汇总压缩吞吐 +6.86%、解压用时缩短 11.82%）。
- **跨平台私有格式互通**：Windows（x64）、macOS（Apple Silicon ARM64 与 Intel x86_64）、Linux（x86_64）共享同一套 `.zpg` / `.zp` / `.pak` 编码格式与 AES 加密格式，可互相压缩和解压（含密码加密归档）。
- **灵活的版本兼容**：解压完全向下兼容（直接解开 1.6 / 1.7 / 1.8 归档）；发压缩包给旧版用户时，GUI 勾选「兼容 1.6 至 1.8 版 ZPG」（`--v16`），或命令行使用 `--v18`（专门兼容 1.8 格式）。
- **原生界面与隐私**：Windows 自绘无边框界面、流畅缩放、最小化进系统托盘；Mac / Linux 使用系统原生标题栏与窗口行为。不收集、不上传显卡型号、个人路径等隐私信息。

## 界面预览

<p align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/docs/screenshot-main.png" alt="LightPress 主界面" width="860">
</p>

## 1.9.0 基准测试

### Silesia 全集对比（211,938,580 字节）

| 压缩器 / 档位 | 输出体积（字节） | 压缩比 | 压缩耗时 | 解压耗时 |
|---|---:|---:|---:|---:|
| **LightPress 1.9.0 L5（CPU 增强）** | **41,669,400** | **5.0862x** | **3.480 s** | **3.711 s** |
| LightPress 1.9.0 L4（CPU 增强） | 43,710,465 | 4.8487x | 2.272 s | 2.458 s |
| 7-Zip -mx1 | 59,126,555 | 3.5845x | 0.68 s | 0.21 s |
| 7-Zip -mx3 | 56,392,855 | 3.7583x | 2.84 s | 0.31 s |
| 7-Zip -mx5 | 49,597,393 | 4.2732x | 22.08 s | 0.95 s |
| 7-Zip -mx9 | 48,688,223 | 4.3530x | 48.47 s | 1.50 s |
| zstd -1 | 73,239,590 | 2.8938x | 0.59 s | — |
| zstd -3 | 66,481,073 | 3.1880x | 0.87 s | — |
| zstd -9 | 59,241,540 | 3.5775x | 3.51 s | — |
| zstd -19 | 52,910,409 | 4.0056x | 76.48 s | — |

> 口径说明：7-Zip 与 zstd 行为沿用的历史基线数据；LightPress 行为 1.9 正式版实测（CPU 增强模式，24 线程上限，三轮中位数；GUI 实测 CPU 与默认 GPU 输出归档一致）。LightPress 1.9 L5 压缩比比 7-Zip `-mx5` 高约 **19.0%**、比 `-mx9` 高约 **16.8%**（压缩比直接可比；跨批次耗时会受负载影响）。

### 1.9 五套完整语料实测（三轮中位数）

| 语料 | 输入字节 | 1.9 L5 归档字节 | L5 压缩比 | L5 压缩 s | L5 解压 s | L4 压缩比 |
|---|---:|---:|---:|---:|---:|---:|
| Silesia | 211,938,580 | 41,669,400 | 5.0862x | 3.480 | 3.711 | 4.8487x |
| enwik9 | 1,000,000,000 | 207,723,826 | 4.8141x | 15.855 | 6.860 | 4.5900x |
| enwik8 | 100,000,000 | 23,809,090 | 4.2001x | 1.889 | 0.964 | 3.9978x |
| Calgary | 3,141,622 | 711,056 | 4.4182x | 0.167 | 0.293 | 4.4182x |
| Canterbury | 2,810,784 | 418,935 | 6.7094x | 0.145 | 0.215 | 6.7093x |

完整逐轮数据、交叉解压与 GPU 校验记录见 [`reports/Corpora-1.9.md`](reports/Corpora-1.9.md) 与 [`docs/LightPress-1.9-Benchmark.pdf`](docs/LightPress-1.9-Benchmark.pdf)。客观说明：当前压缩比距 10:1 仍有距离，报告中也如实列出了差距。

## 下载与安装（v1.9.1）

前往 **[Releases 最新发布](https://github.com/nikTOvios/LightPress/releases/latest)**（Windows 1.9.1 包在 Latest，Mac / Linux 可点下表直链下载）：

| 文件 | 适用平台与说明 |
|---|---|
| [`LightPress-1.9.1-OneDir-Windows-x64.zip`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-OneDir-Windows-x64.zip) | **Windows 64 位 OneDir 文件夹版 1.9.1（推荐）**：含全部 1.9.1 界面与拖放修复，版本信息 1.9.1.0、关闭 UPX。解压后双击 `LightPress/LightPress.exe`（请连同 `_internal` 文件夹一起使用，不要单独拷走 exe） |
| [`LightPress-1.9.1-OneDir-Windows-x64.zip.sha256`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-OneDir-Windows-x64.zip.sha256) | Windows 1.9.1 OneDir 压缩包 SHA-256 校验值 |
| [`SHA256SUMS-1.9.1.txt`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/SHA256SUMS-1.9.1.txt) | 1.9.1 发布包 SHA-256 清单 |
| [`LightPress-1.9.1-macos-arm64.app.zip`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-macos-arm64.app.zip) | **macOS Apple 芯片**（M1/M2/M3/M4 等，1.9.1 修复版）：解压后首次请右键 `LightPress.app` →「打开」 |
| [`LightPress-1.9.1-macos-x86_64.app.zip`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-macos-x86_64.app.zip) | **macOS Intel 处理器**版（1.9.1 修复版）：首次同样右键「打开」 |
| [`LightPress-1.9.1-linux-x86_64.tar.gz`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-linux-x86_64.tar.gz) | **Linux x86_64**（Ubuntu 22.04+/Debian 12+，1.9.1 修复版）：解压后运行 `bash install.sh`（免 root 安装） |

Mac / Linux 版本默认使用 CPU 增强模式（DirectCompute 为 Windows 专有技术），原生支持 ZIP / 7z（需系统 `libarchive`，macOS 一般已自带，Ubuntu/Debian 可执行 `sudo apt-get install libarchive13`）。

## 版本兼容与加密注意

- **解压**：1.9.1 / 1.9.0 直接解压 1.6 / 1.7 / 1.8 产生的全部 ZPG / ZP / PAK 归档，无需勾选兼容开关。
- **压缩发给旧版**：默认 L4/L5 增强归档含 ZBW5 或新版上下文模型，需 1.9 及以上版本解压；给 1.8 用户在命令行加 `--v18`，给 1.6～1.8 用户加 `--v16`（或打开 GUI「兼容 1.6 至 1.8 版 ZPG」开关）。`--v16` 与 `--v18` 互斥。
- **加密与格式**：原生加密为 PBKDF2-HMAC-SHA256（600,000 轮）+ AES-256-CTR + HMAC-SHA256；口令走环境变量或管道，不进命令行。ZIP 支持密码处理，7z 暂不支持加密压缩。

## 参与贡献（欢迎提交 PR）

欢迎提 Issue 反馈 Bug、提出建议，也**欢迎任何人直接提交 Pull Request**（不需要预先获得邀请或写权限）：

1. **Fork** 本仓库到你自己的 GitHub 账号下，并克隆你 Fork 的仓库到本地；
2. 从 `main` 拉一个分支：Bug 修复用 `fix/xxx`，新功能用 `feature/xxx`，文档用 `docs/xxx`；
3. 修改并本地验证后，把分支 push 到你自己的 Fork；
4. 回到本仓库 [Pull Requests](https://github.com/nikTOvios/LightPress/pulls) 页面点击 **New pull request** → 点 **compare across forks** → 选择你的分支，按 PR 模板填写提交即可。

- 首次给本仓库提 PR 时，GitHub 会提示需要维护者手动点一次 **Approve and run** 才会运行自动 CI（GitHub 防滥用默认机制，不影响 PR 提交和查看改动）。
- 详细规范与兼容性要求见 [CONTRIBUTING.md](CONTRIBUTING.md)，社区行为准则见 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)；安全漏洞请按 [SECURITY.md](SECURITY.md) 通过 GitHub Security Advisories 私下报告。
- 想交流想法或提问？欢迎到 [Discussions 讨论区](https://github.com/nikTOvios/LightPress/discussions) 发帖。

**测试命令**
- Windows：`python tests\regress.py`
- macOS / Linux：`python3 scripts/build_posix.py && python3 tests/regress.py`

## 从源码构建

**Windows（PyInstaller OneDir 文件夹模式，带版本信息、关 UPX）**

~~~powershell
.\build-onedir.ps1            # 重新编译 C 引擎并打包 OneDir 到 dist/LightPress/
.\build-onedir.ps1 -UseBuiltEngines   # 复用 build/ 中已有引擎直接打包
~~~

**macOS / Linux**

~~~bash
python3 scripts/build_posix.py      # 编译原生引擎并做加密标准向量自检
python3 scripts/package_posix.py    # PyInstaller 打包 GUI（macOS .app.zip / Linux .tar.gz）
~~~

## 项目结构

| 路径 | 内容 |
|---|---|
| `gui/` | 图形界面源码与图标、界面资源 |
| `src/` | 原生 C 引擎源码与跨平台兼容层（`posix_compat.*`、`lp_simd.h`、`zfuse-gpu-posix.c`） |
| `build-onedir.ps1`、`packaging/version_info.txt` | Windows OneDir 打包脚本与版本资源定义 |
| `scripts/` | macOS / Linux 引擎构建、打包与安装脚本 |
| `tests/` | 回归测试、双参照互读测试（`make_interop.py`）与基准脚本 |
| `reports/`、`docs/` | 基准报告、PDF 报告与说明文档 |

## 许可证

本项目基于 [MIT](LICENSE) 许可证开源。欢迎到 **[nikTOvios/LightPress](https://github.com/nikTOvios/LightPress)** 点亮 Star！
