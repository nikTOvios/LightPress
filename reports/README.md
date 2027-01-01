# LightPress 性能与兼容性报告导读

## 当前正式版（1.9.0）报告
- [`Corpora-1.9.md`](Corpora-1.9.md) — **1.9 L5 / L4 五组完整标准语料详细报告**（Canterbury、Calgary、enwik8、enwik9、Silesia，三轮配对计时）
- [`Corpora-1.9.json`](Corpora-1.9.json) / [`Corpora-1.9-trials.csv`](Corpora-1.9-trials.csv) — L5 逐轮原始计时与汇总数据
- [`Corpora-L4-1.9.json`](Corpora-L4-1.9.json) — L4 逐轮对照数据
- [`Corpora-compat-1.9.json`](Corpora-compat-1.9.json) — 1.8 ↔ 1.9 交叉解压、GPU 编码与回退检查记录
- [`../docs/LightPress-1.9-Benchmark.pdf`](../docs/LightPress-1.9-Benchmark.pdf) — 9 页排版版性能报告

> 说明：1.9 报告测量的是版本号标记为 `1.9.0-dev` 的同一份引擎二进制；正式版 `1.9.0` 仅将版本字符串改为 `1.9.0`，压缩产物归档字节与该引擎逐字节一致（已实测验证）。`Corpora-1.9.md` 中硬件 CPU 具体型号已按隐私惯例做概括处理，所有性能数值保持原值。
> PDF 为原始报告原文。

## 历史报告（按版本留档，口径不同请勿直接横向比耗时）
- 1.8 系列：`Corpora-1.8.md`、`Corpora-1.8.json`、`Corpora-L4-1.8.json`、`Corpora-compat-1.8.json`、`corpora-sha256.json`
- 1.7 / 1.6 历史 Silesia 报告：`Silesia-1.7.md`、`Silesia-1.7.json`、`Silesia.md`、`Silesia.json`、`Compatibility.json`、`silesia-sha256.json`

## 隐私与真实性说明
所有文本报告均隐去具体硬件型号、个人目录与用户名；所有压缩比、字节数、耗时、SHA-256 与汇总数据均与实测记录一致，未做数值修改。
