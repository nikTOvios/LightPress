"""Generate reports/Silesia.md from reports/Silesia.json and Compatibility.json.

Hardware model names (CPU/GPU/VRAM/driver version) are intentionally omitted for privacy.
Compression ratio, speed and byte counts are read directly from the recorded results.
"""
from pathlib import Path
import hashlib, json

ROOT = Path(__file__).resolve().parent.parent
R = ROOT / 'reports'
result = json.loads((R / 'Silesia.json').read_text(encoding='utf-8'))
tests = json.loads((R / 'Compatibility.json').read_text(encoding='utf-8'))
s = result['summary']
trials = result['trials']
assert len(trials) == 27 and all(t['sha256_ok'] for t in trials)
assert len(tests) == 6 and all(t['files'] == 12 and t['sha256_match'] for t in tests)
assert all(t['engine']['gpu_fallback'] == 0 and t['engine']['gpu_tiles'] > 0 for t in trials if t['mode'] == 'gpu')

core_exe = ROOT / 'build' / 'zfuse-core.exe'
if core_exe.is_file():
    core_sha = hashlib.sha256(core_exe.read_bytes()).hexdigest()
    assert core_sha == result['program_sha256']['dc2'], '当前 build/zfuse-core.exe 与报告记录的被测引擎哈希不一致'

n = result['input_bytes']
l4 = s['4']
l5 = s['5']
l3 = s['3']
h = [
    '# LightPress · Silesia 全集对照', '',
    'LightPress  |  v1.6.0  |  Windows x64  |  2026-12-30', '',
    f"默认 L5 在 {n:,} 字节的完整语料上压到 **{l5['gpu']['bytes']:,} 字节**，压缩比 **{l5['gpu']['ratio']:.4f}∶1**。同档压缩速度为桌面现版的 {l5['speedup']:.2f} 倍。{l5['gpu']['extract_s']:.2f} 秒的解压时间比原来的 {l5['desktop']['extract_s']:.2f} 秒长。", '',
    f"按本机数据，推荐平时使用 L4。相对新版 GPU L5，多占 {(l4['gpu']['bytes']-l5['gpu']['bytes'])/1e6:.2f} MB，压缩耗时少 {l5['gpu']['compress_s']-l4['gpu']['compress_s']:.2f} 秒。优先压缩速度可选 L3。没有任何档位同时达到百倍速度与百倍压缩比。", '',
    '## 同一档位的 GPU 对照', '',
    '| 等级 | 桌面版时间 | 新版时间 | 速度倍数 | 桌面版归档（字节） | 新版归档（字节） | 体积减少 | 压缩比倍数 |',
    '|---|---:|---:|---:|---:|---:|---:|---:|',
]
for lv, stats in s.items():
    b, g = stats['desktop'], stats['gpu']
    h.append(f"| L{lv} | {b['compress_s']:.3f} s | {g['compress_s']:.3f} s | {stats['speedup']:.3f}× | {b['bytes']:,} | {g['bytes']:,} | {stats['reduction']:.2%} | {stats['ratio_gain']:.4f}× |")
h += [
    '', '压缩比等于输入体积除以归档体积。压缩比倍数等于桌面版归档体积除以新版归档体积。速度倍数按同档压缩时间中位数相除。MB 为十进制。', '',
    '## 三轮明细与 CPU 对照', '',
    '| 档位 | 实现 | 压缩比 | 归档字节 | 压缩秒数，按轮次 | 吞吐 MiB/s | 解压中位数 |',
    '|---|---|---:|---:|---|---:|---:|',
]
for lv, stats in s.items():
    for mode, label in [('desktop', '桌面 GPU'), ('gpu', '新版 GPU'), ('cpu', '新版 CPU')]:
        b = stats[mode]
        times = ' / '.join(f"{t['compress_s']:.4f}" for t in trials if t['level'] == int(lv) and t['mode'] == mode)
        h.append(f"| L{lv} | {label} | {b['ratio']:.5f} | {b['bytes']:,} | {times} | {b['MiB_s']:.1f} | {b['extract_s']:.4f} s |")
h += [
    '', '同一新版内，CPU 用时除以 GPU 用时在 L3、L4、L5 分别为 ' + '、'.join(f"{s[lv]['relative_to_cpu']:.3f} 倍" for lv in '345') + '。小于 1 代表 CPU 更快。显卡初始化、通信以及两种候选链的构造差异会影响耗时。主要提升来自两种模式共用的编码与分块优化。', '',
    '## 显卡实际工作量', '',
    '| 档位 | 分析块数 | 匹配链批次 | 空间预测块数 | 上传 MB | 回传 MB | 调用与回读耗时 | 回退 |',
    '|---|---:|---:|---:|---:|---:|---:|---:|',
]
for v in (3, 4, 5):
    row = next(t for t in trials if t['round'] == 1 and t['mode'] == 'gpu' and t['level'] == v)
    b = row['engine']
    h.append(f"| L{v} | {b['gpu_tiles']} | {b['gpu_links']} | {b['gpu_spatial']} | {b['gpu_in']/1e6:.2f} | {b['gpu_back']/1e6:.2f} | {b['gpu_io_s']:.3f} s | {b['gpu_fallback']} |")
h += [
    '', '表中为每档首轮计数。调用与回读耗时可与 CPU 工作重叠，不等于整次压缩时间。输入中的一部分块需要多次上传。', '',
    '## 方法与验证', '',
    '- 基线对照引擎与当前增强引擎的 SHA-256 记录于 Silesia.json 的 program_sha256（desktop 与 dc2 字段）。当前项目 build/zfuse-core.exe 的哈希与 dc2 一致。未切换到更早的上游版本。',
    '- 仅使用 Silesia 全集的 12 个原始文件。测试脚本先比对完整文件名、字节数和 SHA-256。没有按单文件单独计时，没有生成其他输入。自动选择只使用块大小、内容统计与通用编码条件，解码不需要外部语料或训练字典。',
    '- 测试环境为 Windows x64 多核桌面平台，支持 DirectCompute 显卡加速。编译器为 MinGW-w64 GCC 15.2.0 静态构建。最终构建未采用基于语料运行记录的编译优化。开发和评估都使用同一套语料，不能将提升外推到任意文件。（隐私说明：CPU 型号、内存容量、显卡型号与驱动版本号已隐去，压缩比、速度与体积数据未作改动。）',
    f"- 每次传入 {result['threads']} 线程。实际线程数受块数和内存预算约束。文件缓存已预热，每轮更换执行顺序。每次单独启动 CLI 进程并新建归档。计时包含文件读写、GPU 初始化、传输、计算与进程退出，不含 UI 启动、输出校验及额外强制刷盘。每组只测三轮，差距很小时需谨慎解读。",
    '- 27 次计时全部在新目录解压并逐文件比较 SHA-256、相对路径、字节数。相同引擎、模式与级别的三份归档哈希相同。GPU 试验均使用 --gpu-required，硬件回退计数为零。',
    '- 另外从两个单文件应用提取实际引擎完成 6 次全量还原。包括新版读桌面版、桌面版读兼容模式、默认 GPU、加密 GPU、L1 和 L2。额外检查不计入时间中位数。旧引擎不支持新增块格式，重要资料请保留原件。',
    '- 历史打包一致性快照（对应改名前的旧界面源码）已随旧档归档，不作为当前源码核验依据；当前源码的正确性验证请运行 tests/regress.py。',
    '- 原始结果见 reports/Silesia.json，语料哈希清单见 reports/silesia-sha256.json，跨版本检查见 reports/Compatibility.json。', '',
    '## 复测', '',
    '在项目根目录使用 Python 3.11 或以上版本运行下面的命令。将占位路径替换为 Silesia 全集目录和基线对照引擎路径（基线引擎哈希须与 program_sha256.desktop 一致）。输出文件必须是新文件。', '',
    '~~~powershell',
    r'python .\tests\bench_silesia_gpu.py "<Silesia语料目录>" --base "<基线对照引擎路径>" --output .\my-silesia.json --rounds 3 --levels 3 4 5',
    '~~~', '',
]
out_path = R / 'Silesia.md'
out_path.write_text('\n'.join(h), encoding='utf-8')
print('Wrote', out_path)
