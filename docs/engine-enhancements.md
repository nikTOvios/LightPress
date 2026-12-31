# LightPress 增强编码与容器格式说明

适用版本：LightPress v1.6.0（Windows x64）

## 定位与选择

LightPress 图形界面提供原生增强、兼容、仅打包以及 ZIP / 7z 处理能力：

- **GPU / CPU（增强模式）**：生成 `.zpg` 归档（外层标识 `ZPG1`）。使用本版即可在没有显卡的设备上解压。
- **兼容模式**：生成 `.zp` 归档，编码路径与上游轻量版一致，便于交给旧版使用者打开。
- **仅打包**：调用原生打包器生成 `.pak`（PACK1 明文 / PAK2 加密），不压缩。
- **ZIP / 7z**：调用系统 `archiveint.dll`（libarchive）处理标准 ZIP 与 7z 归档，支持 ZIP 加密解压与密码输入；该能力不影响原生引擎的压缩比与速度。

优先节省空间时可选 L5，兼顾速度与体积时推荐 L4，追求较短压缩时间时可选 L3。实测数据见 [`../reports/archive/1.6/Silesia.md`](../reports/archive/1.6/Silesia.md)。

## 编码与结构特性

- **输入组织**：输入按文件边界组织，多个小文件仍可共用帧；大文件尽量均分。L3、L4、L5 的帧大小上限为 3、6、16 MiB。读入、显卡任务、CPU 编码及按帧写出可交叠进行。
- **DirectCompute 分析**：计算字节分布、数字与字母比例、相邻 16 位样值接近程度；对疑似二维数据并行搜索行距并在 GPU 计算中值边缘预测残差，CPU 写入前检查残差；对二进制数据比较字节间隔匹配率，周期特征明显时才按列处理。
- **匹配与熵编码**：需要 LZ 匹配的帧才下载匹配链；高档位引入短匹配距离表，按位置建立分布并使用区间编码。
- **块排序与上下文混合**：适合块排序的输入使用 SA-IS 排序与 ZBW3 概率估计（结合近期秩、游程与符号状态）；其他块可使用逐位更新的整数上下文混合编码。编码器能回退到直接存储。分流由通用内容统计控制，不使用样本名称、哈希或固定语料字典。
- **完整性校验**：增强压缩载荷包含还原结果的 CRC32C，在逆 BCJ 变换前完成校验；同时保留旧版解码能力。加密外层沿用 ZPK3 / PAK2 认证结构。

## 构建与复测

在项目根目录使用 PowerShell 运行（需 MinGW-w64 GCC；冻结单文件界面还需 Python 3.11+、PyInstaller 和 Pillow）：

~~~powershell
# 仅打包已验证的 build 引擎（不重新编译 C 引擎，保证引擎字节不变）
.\build-single.ps1 -UseBuiltEngines -SilesiaOnly

# 完整编译 + 冻结单文件 + 自检
.\build-single.ps1
~~~

回归测试与基准脚本统一位于 `tests/` 目录：

~~~powershell
python .\tests\regress.py
python .\tests\test_gui_gpu.py
python .\tests\bench_silesia_gpu.py "<Silesia语料目录>" --base "<基线对照引擎路径>" --output .\my-silesia.json --rounds 3
~~~

Silesia 语料清单与哈希见 `reports/datasets/silesia-sha256.json`。基线对照引擎哈希见 `reports/archive/1.6/Silesia.json` 中的 `program_sha256.desktop`。复测脚本写入的 `device_log` 已去除显卡型号行，详细说明见 `reports/README.md`。
