# LightPress 1.8.0-dev 无损压缩基准

2026 年 12 月 31 日 · Windows x64 · 增强 ZPG · 同机比较 1.7.0-dev 和 1.8.0-dev

**L5 三轮压缩耗时中位数在五组上均有下降。** Canterbury 少用 6,398 字节，Calgary 少用 2,760 字节。两组的实际压缩线程分别从 1 增至 6 和 10。enwik8、enwik9 和 Silesia 的归档与 1.7 逐字节一致。所有压缩比均低于 10∶1。

## CPU L5 每版本三轮中位数

| 语料 | 压缩比 1.7 → 1.8 | 1.8 归档字节 | 压缩秒数 1.7 → 1.8 | 吞吐变化 | 1.8 MiB/s | 解压秒数 1.7 → 1.8 |
|---|---:|---:|---:|---:|---:|---:|
| Canterbury | 6.3520 → 6.4452 | 436,104 | 0.319 → 0.187 | +70.39% | 14.32 | 0.648 → 0.234 |
| Calgary | 4.3423 → 4.3590 | 720,729 | 0.377 → 0.257 | +46.76% | 11.68 | 0.850 → 0.356 |
| enwik8 | 4.1943 → 4.1943 | 23,841,820 | 2.465 → 2.390 | +3.15% | 39.91 | 2.270 → 2.302 |
| enwik9 | 4.8003 → 4.8003 | 208,320,393 | 21.055 → 18.978 | +10.95% | 50.25 | 10.145 → 10.546 |
| Silesia | 5.0682 → 5.0682 | 41,817,279 | 4.137 → 3.847 | +7.53% | 52.53 | 4.554 → 4.356 |

enwik8 提升很小，第三轮新版比旧版慢约 0.02 秒。enwik9 第三轮也慢于旧版。两组解压时间中位数分别增加约 0.03 秒和 0.40 秒。压缩速度会随负载波动，三轮数据不足以保证每次运行都能提速。

作为总量参考，保留 enwik9、Silesia、Canterbury、Calgary 四套原样输入，避免另加 enwik8 的 1 亿重叠字节。四个独立归档的原始总量为 1,217,890,986 字节，1.7 的归档合计 251,303,663 字节，1.8 合计 251,294,505 字节，合计压缩比从 4.84629∶1 到 4.84647∶1。各组压缩中位数相加从 25.888 秒降至 23.269 秒，按该口径吞吐提高 11.25%。两套小语料各自保留了相同内容的 pic 和 ptt5。这个参考值只用于估算分开压缩这四组的工作量。

## CPU L4 每版本单轮检查

| 语料 | 压缩比 1.7 → 1.8 | 1.8 归档字节 | 压缩秒数 1.7 → 1.8 | 吞吐变化 | 1.8 MiB/s | 解压秒数 1.7 → 1.8 |
|---|---:|---:|---:|---:|---:|---:|
| Canterbury | 6.3520 → 6.4452 | 436,105 | 0.331 → 0.169 | +95.78% | 15.84 | 0.695 → 0.260 |
| Calgary | 4.3423 → 4.3589 | 720,730 | 0.394 → 0.301 | +31.04% | 9.95 | 0.924 → 0.354 |
| enwik8 | 3.9920 → 3.9920 | 25,050,036 | 1.947 → 1.925 | +1.12% | 49.54 | 1.142 → 1.231 |
| enwik9 | 4.5777 → 4.5777 | 218,449,442 | 15.815 → 14.607 | +8.27% | 65.29 | 9.383 → 9.570 |
| Silesia | 4.8391 → 4.8391 | 43,797,006 | 2.872 → 2.735 | +5.03% | 73.91 | 2.828 → 2.916 |

L4 只运行一轮，用于检查不同档位的归档体积和完整还原。单轮波动较大，请以 L5 多轮结果判断本次速度变化。

## 语料与计时

| 输入 | 文件数 | 原始字节 | 来源与核对方式 |
|---|---:|---:|---|
| Canterbury | 11 | 2,810,784 | [标准版镜像](https://www.data-compression.info/Corpora/CanterburyCorpus/)，核对文件名、长度和 ZIP CRC |
| Calgary | 14 | 3,141,622 | [标准版镜像](https://www.data-compression.info/Corpora/CalgaryCorpus/)，核对文件名、长度和 ZIP CRC |
| enwik8 | 1 | 100,000,000 | enwik9 的前 1 亿字节，匹配发布方 MD5 和 SHA-1 |
| enwik9 | 1 | 1,000,000,000 | [Large Text Compression Benchmark 原始下载页](https://mattmahoney.net/dc/textdata.html)，匹配发布方 MD5 和 SHA-1 |
| Silesia | 12 | 211,938,580 | 逐文件匹配项目已有的 [Silesia 清单](silesia-sha256.json) |

[坎特伯雷大学语料目录](https://corpus.canterbury.ac.nz/descriptions/)列出标准版组成。本次大学下载站暂时无法直接访问，两套小语料使用上表所列镜像。[新增 27 个文件的 SHA-256 清单](corpora-sha256.json)由本次实际输入生成，供重复核对。镜像 ZIP 文件的 SHA-256 如下。

- canterburycorpus.zip　405fee48aa1625bbfa13064fbefb03ab92b92af69d3dbf586214804ed9f171bf
- calgarycorpus.zip　8b085f236246f53a3452340cbea8dd7061301053ae90e330c52ec1723707ee00

每组各压成一个 ZPG。原始文件总字节数除以完整归档字节数得到压缩比，计入容器、索引和所有编码信息。与逐文件压缩后取平均的排行榜口径不同。两版都请求 24 线程，实际线程由分块数和内存预算限制。每轮交换两版的先后顺序，串行运行，未清空系统缓存。用进程外时钟分别测量压缩、解压，包含进程启动、文件读写。文件清单检查与哈希计算独立于计时。吞吐提升等于旧版压缩秒数除以新版压缩秒数再减一，MiB 取 1,048,576 字节。

[三轮 L5 原始数据](Corpora-1.8.json)和[单轮 L4 原始数据](Corpora-L4-1.8.json)共包含 40 次压缩和 40 次解压。每一次都核对了还原后的全部路径、文件长度和 SHA-256。每套语料和每个版本在同一档位的多轮归档哈希保持一致。测试用到了这些语料进行参数选择，其他数据上的表现需要单独测量。

## 代码改动和兼容性

- 总长不超过 8 MiB 的多文件输入在增强 L4、L5 下按文件边界分组。不到 64 KiB 的短片段优先合并，达到 768 KiB 后可以切开。小于 2 MiB 的帧跳过 BWT 排序，符合条件的二进制块使用对齐上下文模型。
- SA-IS 递归时复用后缀数组存放缩减后的序列，在最后一遍倒序扫描直接写出 BWT 列。内存预算按同时存活的排序和上下文模型工作区计算。归档没有增加外部词典，也没有按语料名选用编码器。
- [七次交叉解压](Corpora-compat-1.8.json)覆盖新版严格 GPU 模式写入的五套 L5 归档，由 1.7 逐一解压。另用新版解压由 1.7 CPU 生成的 Canterbury 和 Calgary 归档。全部校验通过，无 GPU 回退。这部分只做兼容性检查。
- 将单文件 GUI 里内嵌的引擎同实际测量的二进制核对。用 Silesia 从 GUI 任务入口测试 CPU L5、GPU L5、CPU L5 兼容模式，并和命令行的归档哈希比较。三项全部通过，兼容模式的产物另由 1.6 解压。测试未启动交互窗口。

## 复测

使用 Windows x64 与 Python 3.11 以上版本，进入解压后的 LightPress 目录。程序包中带有对照引擎，语料单独获取。每次复测指定新的输出路径。

~~~powershell
python tests/get_corpora.py
python tests/bench_corpora.py --levels 5 --rounds 3 --output reports/repeat-L5.json
python tests/bench_corpora.py --levels 4 --rounds 1 --output reports/repeat-L4.json
python tests/check_corpora_compat.py --output reports/repeat-compat.json
python tests/check_silesia_gui.py build/corpora/silesia --report reports/repeat-L5.json
~~~

前两项计时只需 Python 标准库和包中的引擎。交叉解压检查需支持 DirectCompute 的显卡，GUI 检查还需 PyInstaller、Pillow 与 Tk。使用本地下载包时，可把第一行替换为下方第一条。准备 enwik9.zip、canterburycorpus.zip、calgarycorpus.zip 以及已解压的 Silesia 目录。后两条命令用于检查现有输入和单独复测 enwik9。

~~~powershell
python tests/get_corpora.py --offline --archives "D:\Downloads" --silesia "D:\Silesia"
python tests/get_corpora.py --offline
python tests/bench_corpora.py --suites enwik9 --levels 5 --rounds 3 --output reports/repeat-wiki.json
~~~

[准备语料](../tests/get_corpora.py) · [成对测试](../tests/bench_corpora.py) · [跨版本还原](../tests/check_corpora_compat.py) · [GUI 任务检查](../tests/check_silesia_gui.py)
