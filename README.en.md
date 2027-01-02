<div align="center">
  <img src="https://raw.githubusercontent.com/nikTOvios/LightPress/main/gui/assets/lp/logo-rounded.png" alt="LightPress Logo" width="96">
  <h1>LightPress</h1>
  <p><b>Cross-platform lossless compression with a native enhanced engine</b><br>DirectCompute GPU acceleration (Windows) · ZIP / 7z support · Interoperable private format across desktop OSes</p>
  <p>
    <a href="https://github.com/nikTOvios/LightPress/releases/latest"><img src="https://img.shields.io/github/v/release/nikTOvios/LightPress?color=2f7cf6&label=release" alt="Release"></a>
    <img src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-blue" alt="Platform">
    <a href="https://github.com/nikTOvios/LightPress/actions/workflows/ci.yml"><img src="https://github.com/nikTOvios/LightPress/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="License"></a>
  </p>
  <p><a href="README.md">简体中文</a> | <b>English</b></p>
</div>

---

## What's fixed in 1.9.1 (2027-01-02)

- **Drag-and-drop crash fixed**: Files dropped into the window no longer crash the app on Python 3.14. Drops are now handled by a small native C hook DLL with zero Python callbacks inside the native window procedure.
- **Progress bar / percentage frozen fixed**: The progress ring, percentage text, and bar now update in real time (plus smooth crawl progress during engine phases that do not emit progress events, such as GPU block output).
- **Confirm dialog overlap & folder extraction layout**: Long paths wrap cleanly without overlapping in overwrite/confirm popups; archives containing multiple top-level entries now extract inside a folder named after the archive instead of scattering files.
- **Better compress settings UX**: New "Output location" picker on the compress page; no automatic Explorer window pops up after a task finishes; archive listing cache makes re-opening listed archives instant; ads stay dismissed permanently once closed. Compression engines are unchanged from 1.9.0 (identical compression ratios and archive format).

## Highlights in 1.9.0

- **Core engine upgrades**: SA-IS bucket shortcut for deep suffix-sort recursion; new **ZBW5** inverse BWT storing 7 extra row indices per block to interleave 8 table lookups during decode (ZBW1–ZBW4 remain readable); context-mixing predictors specialized for text, general binary, and aligned records.
- **Smaller and faster**: L5 archives are smaller than 1.8 on all five full standard corpora, with shorter median compression and decompression times (aggregate compress throughput +6.86%).
- **True cross-platform interop**: Windows (x64), macOS (Apple Silicon & Intel), and Linux (x86_64) share the exact same `.zpg` / `.zp` / `.pak` and AES encryption formats, including password-encrypted archives.
- **Version compatibility**: 1.9.0 reads 1.6–1.8 archives directly. For recipients on older versions, enable "Compatible with 1.6–1.8 ZPG" (`--v16`) in settings or pass `--v18` on the command line (`--v16` and `--v18` are mutually exclusive).

## Benchmarks (Silesia, 211,938,580 B)

| Compressor / Level | Output bytes | Ratio | Compress | Decompress |
|---|---:|---:|---:|---:|
| **LightPress 1.9.0 L5 (CPU enhanced)** | **41,669,400** | **5.0862x** | **3.480 s** | **3.711 s** |
| LightPress 1.9.0 L4 (CPU enhanced) | 43,710,465 | 4.8487x | 2.272 s | 2.458 s |
| 7-Zip -mx1 | 59,126,555 | 3.5845x | 0.68 s | 0.21 s |
| 7-Zip -mx3 | 56,392,855 | 3.7583x | 2.84 s | 0.31 s |
| 7-Zip -mx5 | 49,597,393 | 4.2732x | 22.08 s | 0.95 s |
| 7-Zip -mx9 | 48,688,223 | 4.3530x | 48.47 s | 1.50 s |
| zstd -1 | 73,239,590 | 2.8938x | 0.59 s | — |
| zstd -3 | 66,481,073 | 3.1880x | 0.87 s | — |
| zstd -9 | 59,241,540 | 3.5775x | 3.51 s | — |
| zstd -19 | 52,910,409 | 4.0056x | 76.48 s | — |

See [`reports/Corpora-1.9.md`](reports/Corpora-1.9.md) (Chinese) and [`docs/LightPress-1.9-Benchmark.pdf`](docs/LightPress-1.9-Benchmark.pdf) for full methodology, five-corpus results, and cross-version checks.

## Downloads (v1.9.1)

See **[Latest Release](https://github.com/nikTOvios/LightPress/releases/latest)**:

- **Windows x64 (1.9.1 OneDir, version 1.9.1.0, UPX disabled)**: [`LightPress-1.9.1-OneDir-Windows-x64.zip`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-OneDir-Windows-x64.zip) ([SHA-256](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-OneDir-Windows-x64.zip.sha256)) — extract and run `LightPress/LightPress.exe` (keep `_internal` alongside the exe).
- **macOS Apple Silicon** (1.9.1 build, same compression engine): [`LightPress-1.9.1-macos-arm64.app.zip`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-macos-arm64.app.zip) — first launch: right-click `LightPress.app` → Open.
- **macOS Intel** (1.9.1 build): [`LightPress-1.9.1-macos-x86_64.app.zip`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-macos-x86_64.app.zip) — same right-click Open step.
- **Linux x86_64** (1.9.1 build): [`LightPress-1.9.1-linux-x86_64.tar.gz`](https://github.com/nikTOvios/LightPress/releases/download/v1.9.1/LightPress-1.9.1-linux-x86_64.tar.gz) — extract and run `bash install.sh`.

## Contributing (Pull Requests Welcome!)

Issues and Pull Requests from **anyone** are very welcome — no invitation or write access required:

1. **Fork** this repository to your own GitHub account and clone your fork locally.
2. Create a branch off `main`: `fix/...` for bug fixes, `feature/...` for new features, `docs/...` for documentation.
3. Make your changes, run the tests locally, commit and push to **your fork**.
4. Go to [Pull Requests](https://github.com/nikTOvios/LightPress/pulls) → **New pull request** → **compare across forks**, pick your branch and submit.

- If you are a first-time contributor, GitHub requires the maintainer to click **Approve and run** once before CI runs on your PR (standard anti-abuse protection; it does not block opening a PR).
- Please read [CONTRIBUTING.md](CONTRIBUTING.md) and our [Code of Conduct](CODE_OF_CONDUCT.md). Report security issues privately via [Security Advisories](SECURITY.md).
- Questions or ideas? Join the conversation in [GitHub Discussions](https://github.com/nikTOvios/LightPress/discussions).

**Running tests**
- Windows: `python tests\regress.py`
- macOS / Linux: `python3 scripts/build_posix.py && python3 tests/regress.py`

## Build from source

~~~bash
# Windows OneDir (version info resource + --noupx)
powershell -ExecutionPolicy Bypass -File ./build-onedir.ps1

# Linux / macOS
python3 scripts/build_posix.py
python3 scripts/package_posix.py
~~~

## License

MIT License — see [LICENSE](LICENSE).
