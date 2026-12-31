#!/usr/bin/env python3
"""Build native LightPress C engines (zfuse-core, zfuse-pack) on Linux and macOS.

Windows keeps using its existing MinGW build scripts; this script is for POSIX hosts.
It compiles the pure-CPU enhanced engine (DirectCompute is Windows-only) together with
the POSIX compatibility layer and verifies crypto FIPS/RFC vectors before finishing.
"""
import os
import platform
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(cmd, **kw):
    print('[build_posix] $', ' '.join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def main():
    if sys.platform == 'win32':
        raise SystemExit('Use build-single.ps1 on Windows; build_posix.py is for Linux/macOS.')

    is_mac = (sys.platform == 'darwin')
    machine = platform.machine().lower()
    is_arm = machine in ('arm64', 'aarch64')
    cc = os.environ.get('CC') or ('clang' if is_mac else 'gcc')
    if not shutil.which(cc):
        raise SystemExit('C compiler %r not found (install Xcode Command Line Tools on macOS or build-essential on Linux)' % cc)

    bdir = os.path.join(ROOT, 'build')
    os.makedirs(bdir, exist_ok=True)
    src = os.path.join(ROOT, 'src')

    common = [
        cc, '-std=gnu11', '-O3', '-Wall', '-Wextra',
        '-fstack-protector-strong', '-fno-strict-aliasing',
        '-D_FILE_OFFSET_BITS=64',
        '-I', src,
        '-pthread',
    ]
    # x86_64 baseline already guarantees SSE2; crc_stream uses runtime sse4.2 dispatch via target attribute.
    # ARM64 uses third_party/sse2neon.h for the small SSE2 subset and scalar CRC32C fallback.
    ldflags = ['-pthread']
    if not is_mac:
        ldflags.append('-lm')

    core_sources = [
        'zfuse-core.c', 'posix_compat.c', 'zfuse-gpu-posix.c',
        'zfuse-cm.c', 'zfuse-bwt.c', 'zfuse-crypto.c',
    ]
    pack_sources = ['zfuse-pack.c', 'posix_compat.c', 'zfuse-crypto.c']

    core_out = os.path.join(bdir, 'zfuse-core')
    pack_out = os.path.join(bdir, 'zfuse-pack')
    crypto_test = os.path.join(bdir, 'crypto_selftest')

    run(common + [os.path.join(src, s) for s in core_sources] + ['-o', core_out] + ldflags)
    run(common + [os.path.join(src, s) for s in pack_sources] + ['-o', pack_out] + ldflags)
    run(common + ['-DZFUSE_CRYPTO_TEST', os.path.join(src, 'zfuse-crypto.c'), os.path.join(src, 'posix_compat.c'),
                  '-o', crypto_test] + ldflags)

    for p in (core_out, pack_out, crypto_test):
        os.chmod(p, 0o755)

    print('[build_posix] Running cryptographic vector self-test...', flush=True)
    run([crypto_test], cwd=bdir)
    run([core_out, '--version'])
    run([pack_out, '--version'])

    info = {
        'platform': sys.platform,
        'machine': machine,
        'compiler': cc,
        'core': core_out,
        'pack': pack_out,
    }
    print('[build_posix] Build OK:', info, flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
