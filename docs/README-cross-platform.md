# LightPress macOS 与 Linux 适配说明

本版本在 **LightPress 1.8.0-dev** 基础上完成了跨平台移植，支持在 **macOS（Apple Silicon 与 Intel）** 和 **Linux（x86_64 等）** 上运行。

## 一、跨平台能力一览

| 功能 | Windows | macOS | Linux |
|---|---|---|---|
| 原生增强格式 `.zpg`（L1–L5） | 支持（GPU / CPU） | 支持（CPU 增强管线） | 支持（CPU 增强管线） |
| 兼容格式 `.zp` | 支持 | 支持 | 支持 |
| 仅打包 `.pak` | 支持 | 支持 | 支持 |
| 原生加密（AES-256-CTR + HMAC-SHA256） | 支持 | 支持 | 支持 |
| ZIP 压缩 / 解压（libarchive） | 支持 | 支持（系统自带 libarchive） | 支持（系统 libarchive） |
| 7z 解压 / 压缩（libarchive） | 支持 | 支持（取决于系统 libarchive 编译项） | 支持（取决于系统 libarchive 编译项） |
| DirectCompute GPU 加速 | 支持 | 不支持（自动使用 CPU 增强管线） | 不支持（自动使用 CPU 增强管线） |
| 最小化到后台 | 最小化到系统托盘 | 最小化到 Dock（原生行为） | 最小化到任务栏（原生行为） |
| 窗口外壳 | 无边框自绘圆角 | 系统原生标题栏（原生缩放与全屏） | 系统原生标题栏（原生缩放） |

### 跨平台格式互通

私有格式（`.zpg`、`.zp`、`.pak`）与加密格式（`ZPK3` / `PAK2`）在 Windows、macOS、Linux 之间**格式互通**：
- 同一编码参数下算法输出与 Windows 一致（纯整数编码、CRC32C 多项式校验、纯 C AES/HMAC/PBKDF2，仅随机源按平台使用 BCryptGenRandom 或 `/dev/urandom`）。
- Windows GPU 压缩出的增强归档中含稀疏差分块（模式 3）时，Mac/Linux 使用完全相同的纯 C `zg_unpredict` 解码器解码。
- 跨平台互通已通过双向测试：Windows 压缩 → Linux/macOS 解压核对 SHA-256，以及 Linux/macOS 压缩 → Windows 解压核对 SHA-256。

## 二、macOS 使用说明

发行包：`LightPress-1.8.0-dev-macos-arm64.app.zip`（Apple 芯片 M 系列）或 `LightPress-1.8.0-dev-macos-x86_64.app.zip`（Intel Mac）。

1. 双击 ZIP 解压得到 `LightPress.app`。
2. 包内应用使用 ad-hoc 本地签名（未使用 Apple 付费开发者证书公证）。首次打开若提示「无法验证开发者」或「已损坏」，有两种方法打开：
   - **方法一（推荐）**：在 Finder 中**右键点击 `LightPress.app` → 选择「打开」** → 在弹窗中再次点击「打开」；
   - **方法二（终端）**：执行 `xattr -cr /路径/到/LightPress.app` 清除下载隔离属性，然后正常双击打开。
3. 也可自行构建：在 Mac 上安装 Xcode Command Line Tools（`xcode-select --install`）、Python 3.11+、`pyinstaller`、`pillow`，然后运行：
   ```bash
   python3 scripts/build_posix.py
   python3 scripts/package_posix.py
   ```

## 三、Linux 使用说明

发行包：`LightPress-1.8.0-dev-linux-x86_64.tar.gz`。

1. 解压：
   ```bash
   tar -xzf LightPress-1.8.0-dev-linux-x86_64.tar.gz
   cd LightPress
   ```
2. 直接运行 `LightPress` 二进制，或执行 `./install.sh` 安装到 `~/.local/opt/LightPress` 并在应用菜单中创建「轻压 LightPress」桌面入口。
3. 依赖说明：ZIP/7z 读写依赖系统 `libarchive`（Ubuntu/Debian 包名 `libarchive13` 或 `libarchive5`，通常系统自带；Fedora 包名 `libarchive`）。界面中文显示推荐系统安装 `fonts-noto-cjk`（Ubuntu 桌面版默认已装中文字体）。
4. 自行编译（Ubuntu/Debian）：
   ```bash
   sudo apt-get install -y gcc python3 python3-pip libarchive-dev python3-tk
   python3 scripts/build_posix.py
   python3 scripts/package_posix.py
   ```

## 四、配置与数据目录

- Windows：`%APPDATA%\LightPress\`（设置 `settings.json` 与历史记录 `history.json`）。
- macOS：`~/Library/Application Support/LightPress/`。
- Linux：`$XDG_CONFIG_HOME/LightPress/`（未设置时为 `~/.config/LightPress/`）。

## 五、测试与验证

各平台测试包括：
1. 原生加密 FIPS-197 / RFC 4231 / PBKDF2 向量自检（`scripts/build_posix.py` 自动执行）；
2. `tests/regress.py` 引擎回归套件（边界、超长路径、大头部、五档往返、截断损坏拒绝、加密认证、事务安全、符号链接/重解析点拒绝）；
3. Windows 1.8 真 GPU 基准归档（`test_fixtures/win_ref_interop.zip`）在 Linux/macOS 解压 SHA-256 核对；
4. 打包后 GUI 二进制 `--selftest` 无窗口自检与 ZIP/7z worker 往返黑盒测试；
5. Windows ↔ macOS / Linux 归档交叉互读核对。
