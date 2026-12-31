# LightPress 基准与兼容性报告导读

本目录集中存放基准测试的原始 JSON 与可读报告，所有文件均已隐去具体 CPU 型号、内存容量、显卡型号与驱动版本，**压缩比、压缩/解压耗时、体积与 SHA-256 数值未做任何修改**。

## 文件对照表

| 文件 | 对应版本 / 内容 |
|---|---|
| **`Corpora-1.8.md` / `Corpora-1.8.json`** | **1.8 最新五语料基准（Canterbury / Calgary / enwik8 / enwik9 / Silesia，L5 三轮中位数，与上一版同机配对对比）** |
| `Corpora-L4-1.8.json` | 上述五组语料的 L4 单轮检查数据（归档字节、压缩比、耗时） |
| `Corpora-compat-1.8.json` | 跨版本交叉解压验证（1.8 产物由上一版解压等 7 组检查，全部通过） |
| `corpora-sha256.json` | 五组语料输入文件的 SHA-256 校验清单 |
| **`Silesia-1.7.md` / `Silesia-1.7.json`** | Silesia 全集 **CPU/GPU × L4/L5 三轮配对基准**。其中 **L5 压缩比 5.0682x（41,817,279 字节）的归档与 1.8 正式版逐字节相同**（已在 `Corpora-1.8` 中交叉验证） |
| `silesia-sha256.json` | Silesia 全集 12 个原始文件的官方字节数与 SHA-256 清单 |
| `Silesia.md` / `Silesia.json` | **1.6 历史基准报告**（Silesia 对照基线数据，用于 1.6 → 后续版本对照） |
| `Compatibility.json` | 1.6 时代的跨版本与加密兼容性检查快照（6 项 `sha256_match: true`） |

## 关键 1.8 指标摘要

- **Silesia L5 压缩比**：**5.0682∶1**（41,817,279 B），CPU 与 GPU 产物逐字节一致；L5 压缩吞吐在配对基准中比 1.6 提升约 **10.76%**。
- **Silesia L4 CPU**：压缩比 **4.8391∶1**（43,797,006 B），配对基准压缩中位 2.564 s（较 1.6 提升 25.91%）。
- **五语料 L5（`Corpora-1.8`）**：Canterbury **6.4452x**、Calgary **4.3590x**、enwik8 **4.1943x**、enwik9 **4.8003x**、Silesia **5.0682x**。

## 复测命令

在项目根目录运行（需自行准备语料文件）：

~~~bash
# 五语料 L5 基准（先准备语料，可用 python tests/get_corpora.py 下载公开语料）
python tests/bench_corpora.py --levels 5 --rounds 3 --output reports/repeat-L5.json

# 引擎全量回归与互读测试
python tests/regress.py
python tests/test_zip7z_posix.py
~~~
