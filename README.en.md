<div align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/gui/assets/lp/logo-rounded.png" alt="LightPress Logo" width="96">
  <h1>LightPress</h1>
  <p><b>A modern lossless compressor for Windows</b><br>Native enhanced engine · DirectCompute GPU acceleration · ZIP / 7z support</p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><img src="https://img.shields.io/github/v/release/nikTOvios/LightPress?color=2f7cf6&label=release" alt="Release"></a>
    <a href="https://github.com/nikTOvios/LightPress/releases"><img src="https://img.shields.io/github/downloads/nikTOvios/LightPress/total?color=brightgreen" alt="Downloads"></a>
    <a href="https://github.com/nikTOvios/LightPress/stargazers"><img src="https://img.shields.io/github/stars/nikTOvios/LightPress?style=social" alt="Stars"></a>
    <img src="https://img.shields.io/badge/platform-Windows%20x64-blue?logo=windows" alt="Platform">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  </p>
  <p>
    <a href="README.md">简体中文</a> | <b>English</b>
  </p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><b>Download Installer</b></a> ·
    <a href="reports/Silesia.md"><b>Silesia Benchmark</b></a> ·
    <a href="docs/engine-enhancements.md">Engine Notes</a> ·
    <a href="docs/gpu-acceleration.md">GPU Notes</a>
  </p>
</div>

---

## Screenshot

<p align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/docs/screenshot-main.png" alt="LightPress Main Window" width="860">
</p>

## Features

- **Multi-format**: native enhanced `.zpg`, compatible `.zp`, pack-only `.pak`, plus standard **ZIP** and **7z** compression and extraction.
- **Enhanced codecs & dual paths**: LZ / SA-IS BWT, range coding and context mixing; DirectCompute GPU acceleration with automatic CPU fallback.
- **Strong compression ratio**: reaches **4.8019:1** (44,136,824 bytes) at default L5 on the Silesia corpus, beating 7-Zip `-mx5` (4.2732x).
- **Security**: PBKDF2-HMAC-SHA256 (600,000 iterations) + AES-256-CTR + per-chunk HMAC-SHA256; passphrases never appear on command lines; encrypted ZIP extraction supported.
- **Transactional & safe paths**: writes `.lightpress-tmp-*` files before atomic replacement; blocks absolute paths, `..` traversal and reparse points on extraction.
- **Desktop polish**: Chinese/English UI, history panel, minimize-to-tray, smooth window resizing, and a GitHub Star card on the About tab.

## Benchmarks (Silesia Corpus)

Corpus: official Silesia set (12 files, **211,938,580** bytes). Ratio = uncompressed size ÷ archive size.

**Highlights**: **L5 achieves 4.8019x**, about **12.37% higher ratio than 7-Zip `-mx5`** (4.2732x) and **10.31% higher than `-mx9`** (4.3530x). For daily use **L4** (4.7084x, 3.95 s GPU median) balances size and speed.

| Compressor / Level | Output (bytes) | Ratio | Compress | Decompress |
|---|---:|---:|---:|---:|
| **LightPress L5 (GPU)** | **44,136,824** | **4.8019x** | **5.046 s** | **3.343 s** |
| **LightPress L5 (CPU)** | **44,137,408** | **4.8018x** | **4.733 s** | **3.414 s** |
| LightPress L4 (GPU) | 45,013,318 | 4.7084x | 3.950 s | 3.212 s |
| LightPress L4 (CPU) | 45,012,465 | 4.7084x | 3.482 s | 3.212 s |
| LightPress L3 (GPU) | 54,061,128 | 3.9204x | 1.806 s | 0.635 s |
| LightPress L3 (CPU) | 54,066,571 | 3.9200x | 1.444 s | 0.712 s |
| 7-Zip -mx1 | 59,126,555 | 3.5845x | 0.68 s | 0.21 s |
| 7-Zip -mx3 | 56,392,855 | 3.7583x | 2.84 s | 0.31 s |
| 7-Zip -mx5 | 49,597,393 | 4.2732x | 22.08 s | 0.95 s |
| 7-Zip -mx9 | 48,688,223 | 4.3530x | 48.47 s | 1.50 s |
| zstd -1 | 73,239,590 | 2.8938x | 0.59 s | — |
| zstd -3 | 66,481,073 | 3.1880x | 0.87 s | — |
| zstd -9 | 59,241,540 | 3.5775x | 3.51 s | — |
| zstd -19 | 52,910,409 | 4.0056x | 76.48 s | — |

> **Data provenance**
> - **LightPress rows**: fresh whole-directory measurements of the current version (24 threads, median of 3 runs, native `.zpg` format), replacing older figures.
> - **7-Zip & zstd rows**: retained from earlier historical runs (7-Zip: 24 threads whole-directory; zstd: per-file sum, single-threaded, decompression time not recorded and shown as `—`).
> - Timings vary across measurement dates due to machine load and are provided for reference; **compression ratios on the same corpus are directly comparable**. Native `.zpg` archives require this version to extract; use **Compatibility** mode (`.zp`) for older tools.
> - Environment: Windows x64 (24 threads), MinGW-w64 GCC 15.2.0, 7-Zip 26.06, zstd 1.5.7 (CPU/GPU model names omitted for privacy).
> - Full per-round details and reproduction steps: [`reports/Silesia.md`](reports/Silesia.md) and [`reports/README.md`](reports/README.md). Cross-version compatibility checks: [`reports/Compatibility.json`](reports/Compatibility.json).

## Download & Install

Download from **[Releases (latest)](https://github.com/nikTOvios/LightPress/releases/latest)**:

- `LightPress-Setup-1.6.0.exe` — graphical installer (no admin rights required, installs to `%LOCALAPPDATA%\Programs\LightPress`, only 4 clean files plus shortcuts and an uninstaller).
- `LightPress-Setup-1.6.0.exe.sha256` — SHA-256 checksum file.

Expected installer SHA-256: `ea8647665791c5200e2fa04e66f57afa1a505fe2884f065774fcab11d47f985e`

Verify in PowerShell:

~~~powershell
Get-FileHash .\LightPress-Setup-1.6.0.exe -Algorithm SHA256
~~~

## Build & Test from Source

Requirements: Windows x64, MinGW-w64 GCC (static linking), Python 3.11+, PyInstaller, Pillow.

~~~powershell
.\build-single.ps1 -UseBuiltEngines
python .\tests\regress.py
python .\tests\test_gui_gpu.py
python .\tests\report.py
~~~

## Naming & Compatibility

The product name is **LightPress**. A few remaining `zfuse` identifiers are intentional compatibility contracts (engine binary names such as `zfuse-core.exe`, `ZFUSE_PASS`, and cryptographic HMAC labels such as `"zfuse-frame-v1"`). Changing them would break existing encrypted archives, so they are kept unchanged. Legacy settings are migrated non-destructively to `%APPDATA%\LightPress` on first run.

---

## Contributing & Support

Issues, pull requests and suggestions are welcome. If you find LightPress useful, a **Star** at [nikTOvios/LightPress](https://github.com/nikTOvios/LightPress) is appreciated!

## License

Released under the [MIT](LICENSE) license.
