# LightPress DirectCompute GPU 加速说明

适用平台：Windows x64（需支持 Direct3D 11 FL 11_0 与系统自带 `d3dcompiler_47.dll`，无需安装 CUDA 工具包）

## 工作方式

GPU 模式通过 DirectCompute 分担块分析、数值差分和匹配索引生成，CPU 负责验证、解析、熵编码与文件读写。所有计算结果无损；没有可用显卡或输入规模过小时会回退到 CPU。

| 模式 | 如何处理 | 产物 |
|---|---|---|
| GPU | DirectCompute 生成候选匹配和稀疏差分，CPU 验证、熵编码与读写 | `.zpg` |
| CPU | 软件生成差分和匹配链，使用同一套增强格式 | `.zpg` |
| 兼容 | 原版五档编码路径 | `.zp` |
| 仅打包 | 原生打包器 | `.pak` |

## 命令行用法

源码目录中的原生引擎位于 `build/` 下（二进制接口文件名保持兼容）：

~~~powershell
.\build\zfuse-core.exe --gpu-info
.\build\zfuse-core.exe c "<输入路径>" "<输出.zpg>" 24 5 --gpu
.\build\zfuse-core.exe c "<输入路径>" "<输出.zpg>" 24 5 --gpu-required --adapter 0 --json
.\build\zfuse-core.exe c "<输入路径>" "<输出.zpg>" 24 5 --cpu-pipeline
.\build\zfuse-core.exe test "<输出.zpg>"
.\build\zfuse-core.exe d "<输出.zpg>" "<还原目录>"
~~~

- `--gpu-required` 强制硬件执行，失败时以非零状态退出；默认自动模式允许回退。
- `--adapter N` 指定 DXGI 枚举序号（以 `--gpu-info` 输出为准），默认选择专用显存最多的硬件适配器。
- `--json` 在标准输出逐行输出进度与结束事件；`gpu_links`、`gpu_delta`、`predict_blocks`、`gpu_fallback`、`gpu_io_s` 等计数位于结束事件中。标准错误的 `ACCEL` 行包含设备与传输计数（基准脚本写入报告前会过滤该型号行）。

## 编码与兼容细节

- 计算着色器内嵌在 `src/zfuse-gpu.hlsl.inc`（源码接口文件名保持兼容）。每个输入块在 GPU 上用 4 字节键建立桶并行查找前驱，严格早于当前位置；过密桶有步数上限并回退 CPU 补链，动态规划与贪心路径都会对照源字节核对匹配。
- 对规则整数序列先评估二阶差分并计算整块残差，只回传非零残差的位置和值；不合适时回退通用匹配。
- 明文增强流外层标识为 `ZPG1`（每帧带 CRC32C 与帧序号）；加密外层使用 `ZPK3` 认证加密，内部增强流标识仍为 `ZPG1`。新解码器同时读取 `ZPK2`、`ZPK3` 和 `ZPG1`。**旧版解码器不支持增强块格式，跨版本分发请使用兼容模式 `.zp`。**
- GPU 匹配链存在主机回传开销，小输入或高带宽瓶颈场景下 CPU 可能更快（Silesia 实测 CPU 在 L3/L4/L5 均略快于 GPU，详见 `reports/archive/1.6/Silesia.md`）。

## 构建与测试

测试脚本均位于项目根目录的 `tests/` 下（临时工作目录默认放在系统临时目录，不污染 `build/`）：

~~~powershell
python .\tests\regress.py
python .\tests\regress_gpu.py --old "<基线对照引擎路径>"
python .\tests\test_gui_gpu.py
~~~

需要对比基线引擎与当前引擎时，请显式传入 `--base` 或 `--old` 参数（基线引擎哈希见 `reports/archive/1.6/Silesia.json` 的 `program_sha256.desktop`），测试不会改动 `build/` 中的引擎二进制。
