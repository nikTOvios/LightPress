<div align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/gui/assets/lp/logo-rounded.png" alt="LightPress Logo" width="96">
  <h1>LightPress</h1>
  <p><b>Cross-platform lossless archiver</b><br>Custom enhanced engine · DirectCompute GPU on Windows · Native format interop across Windows, macOS & Linux · ZIP / 7z support</p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><img src="https://img.shields.io/github/v/release/nikTOvios/LightPress?color=2f7cf6&label=release" alt="Release"></a>
    <a href="https://github.com/nikTOvios/LightPress/releases"><img src="https://img.shields.io/github/downloads/nikTOvios/LightPress/total?color=brightgreen" alt="Downloads"></a>
    <a href="https://github.com/nikTOvios/LightPress/stargazers"><img src="https://img.shields.io/github/stars/nikTOvios/LightPress?style=social" alt="Stars"></a>
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-blue" alt="Platform">
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  </p>
  <p>
    <a href="README.md">简体中文</a> | <b>English</b>
  </p>
</div>

## Highlights in 1.8.0

- **Better ratios and faster compression**: Silesia L5 ratio improves from 4.8019x (1.6) to **5.0682x** (41,817,279 bytes, ~5.26% smaller archive); L4 CPU compression throughput is ~25.9% faster vs 1.6. New compact SA-IS suffix sorting with memory reuse and improved context-mixing models.
- **Faster small-folder workloads**: multi-file inputs up to 8 MiB are grouped by file boundaries in L4/L5; Canterbury and Calgary L5 compression are ~70% and ~47% faster.
- **Legacy 1.6 compatibility switch**: enable "让 1.6 版也能解压 ZPG" (or `--v16`) to make ZPG archives readable by LightPress 1.6.
- **Native macOS & Linux support**: native `.zpg` / `.zp` / `.pak` and encrypted archives are interoperable across Windows, macOS (Apple Silicon & Intel) and Linux. Windows keeps DirectCompute GPU acceleration; macOS and Linux use the same enhanced CPU pipeline.

## Screenshot

<p align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/docs/assets/screenshots/screenshot-main.png" alt="LightPress 1.8.0" width="860">
</p>

## Benchmarks

Silesia corpus (12 files, **211,938,580** bytes, whole-directory archive). LightPress rows are new 1.8 measurements; **7-Zip and zstd rows retain their historical measurements** per project policy.

| Compressor / Level | Bytes | Ratio | Compress | Decompress |
|---|---:|---:|---:|---:|
| **LightPress L5 (GPU)** | **41,817,279** | **5.0682x** | **4.245 s** | **4.091 s** |
| **LightPress L5 (CPU)** | **41,817,279** | **5.0682x** | **3.826 s** | **4.048 s** |
| LightPress L4 (GPU) | 43,788,538 | 4.8400x | 2.811 s | 2.588 s |
| LightPress L4 (CPU) | 43,797,006 | 4.8391x | 2.564 s | 2.627 s |
| 7-Zip -mx1 | 59,126,555 | 3.5845x | 0.68 s | 0.21 s |
| 7-Zip -mx3 | 56,392,855 | 3.7583x | 2.84 s | 0.31 s |
| 7-Zip -mx5 | 49,597,393 | 4.2732x | 22.08 s | 0.95 s |
| 7-Zip -mx9 | 48,688,223 | 4.3530x | 48.47 s | 1.50 s |
| zstd -1 | 73,239,590 | 2.8938x | 0.59 s | — |
| zstd -3 | 66,481,073 | 3.1880x | 0.87 s | — |
| zstd -9 | 59,241,540 | 3.5775x | 3.51 s | — |
| zstd -19 | 52,910,409 | 4.0056x | 76.48 s | — |

### 1.8.0 five-corpus L5 results (median of 3 runs, CPU L5)

| Corpus | Archive bytes | Ratio | Compress | Decompress | Throughput (MiB/s) |
|---|---:|---:|---:|---:|---:|
| Canterbury | 436,104 | 6.4452x | 0.187 s | 0.234 s | 14.3 |
| Calgary | 720,729 | 4.3590x | 0.257 s | 0.356 s | 11.7 |
| enwik8 | 23,841,820 | 4.1943x | 2.390 s | 2.302 s | 39.9 |
| enwik9 | 208,320,393 | 4.8003x | 18.978 s | 10.546 s | 50.3 |
| Silesia | 41,817,279 | 5.0682x | 3.847 s | 4.356 s | 52.5 |

Full methodology and per-run data: [`reports/README.md`](reports/README.md) and [`reports/1.8/Corpora.md`](reports/1.8/Corpora.md). Hardware model names and driver versions are intentionally redacted for privacy.

## Downloads (v1.8.0)

See the **[latest release](https://github.com/nikTOvios/LightPress/releases/latest)**:

- **Windows x64**: `LightPress-Setup-1.8.0.exe` (clean GUI installer, no admin required) or portable `LightPress-1.8.0-windows-x86_64.exe`.
- **macOS Apple Silicon (M1–M4)**: `LightPress-1.8.0-macos-arm64.app.zip` — first launch: right-click `LightPress.app` → **Open** (ad-hoc signed, not notarized).
- **macOS Intel**: `LightPress-1.8.0-macos-x86_64.app.zip` — right-click → **Open** on first launch.
- **Linux x86_64**: `LightPress-1.8.0-linux-x86_64.tar.gz` — extract and run `bash install.sh` (installs into `~/.local/opt/LightPress` without root). ZIP/7z support uses system `libarchive` (e.g. `sudo apt-get install libarchive13`).

## Build from source

- **Windows**: MinGW-w64 GCC + Python 3.11+ (`PyInstaller`, `Pillow`) → run `.\build-single.ps1`, then `python tests/regress.py`.
- **Linux / macOS**:
  ```bash
  python3 scripts/build_posix.py
  python3 scripts/package_posix.py
  python3 tests/regress.py
  python3 tests/test_zip7z_posix.py
  ```

## Compatibility & License

A few `zfuse` names in C sources and environment variables (e.g. `ZFUSE_PASS`, engine binary interface names, `"zfuse-frame-v1"` auth tag) are part of the on-disk encryption/compatibility contract and are kept intentionally. Licensed under [MIT](LICENSE).
