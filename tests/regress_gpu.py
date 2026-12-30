"""Integration tests for DirectCompute compression and CPU-only recovery.
No files are retained. Use --software-only on computers without a GPU.
"""
from pathlib import Path
import argparse
import json
import os
import random
import struct
import subprocess
import tempfile
from bench_gpu import inventory, sha


ap = argparse.ArgumentParser(description=__doc__)
ROOT = Path(__file__).resolve().parent.parent
ap.add_argument('--core', type=Path, default=ROOT / 'build' / 'zfuse-core.exe')
ap.add_argument('--old', type=Path, default=None, help='baseline executable path')
ap.add_argument('--software-only', action='store_true')
ap.add_argument('--adapter', type=int)
args = ap.parse_args()
if args.old is None:
    ap.error('请用 --old 指定基线对照引擎路径')
core = args.core.resolve(strict=True)
old = args.old.resolve(strict=True)
rng = random.Random(5087)
accelerate = ['--cpu-pipeline'] if args.software_only else ['--gpu-required']
if args.adapter is not None and not args.software_only:
    accelerate.extend(['--adapter', args.adapter])
count = 0


def check(ok, reason):
    global count
    if not ok:
        raise AssertionError(reason)
    count += 1


def call(*cmd, exe=core, pw=None, fail=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('ZFUSE_', 'LIGHTPRESS_', 'ZBWT'))}
    if pw is not None:
        env.update(ZFUSE_PASS=pw, ZFUSE_KDF_ITERS='1000')
    p = subprocess.run([str(exe), *map(str, cmd)], capture_output=True, timeout=150,
                       env=env, stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    check((p.returncode > 0 if fail else p.returncode == 0) and p.returncode < 128,
          (cmd, p.returncode, p.stderr[-600:]))
    return p.stdout


def encode(src, name, lv=5, pw=None, flags=None, nt=4):
    archive = folder / (name + '.zpg')
    f = accelerate if flags is None else flags
    log = call('c', src, archive, nt, lv, *f, '--json', pw=pw)
    finish = json.loads(log.splitlines()[-1])
    check(finish['status'] == 'ok' and finish['bytes_out'] == archive.stat().st_size, name)
    if '--gpu-required' in f:
        check(finish['gpu_links'] + finish['gpu_delta'] > 0 and finish['gpu_fallback'] == 0, name)
    return archive, finish


def verify(src, archive, pw=None, exe=core):
    target = folder / (archive.stem + '-out')
    call('test', archive, '--threads', 3, pw=pw, exe=exe)
    call('list', archive, '--threads', 2, pw=pw, exe=exe)
    call('d', archive, target, '4', pw=pw, exe=exe)
    check(inventory(src) == inventory(target), archive.name + ' content, names, empty directories')


with tempfile.TemporaryDirectory(prefix='lightpress-验证-') as tmp:
    folder = Path(tmp)
    tree = folder / '目录 含空格'
    (tree / 'sub' / 'empty').mkdir(parents=True)
    (tree / 'zero').write_bytes(b'')
    (tree / 'sub' / 'letters.txt').write_bytes(
        b''.join(b'alpha 123 beta sample date %05d entry %d end\n' % (i, i % 21) for i in range(18001)))
    (tree / 'sub' / 'blob.dat').write_bytes(rng.randbytes(310093))
    (tree / '重复.bin').write_bytes((rng.randbytes(13001) * 44) + b'\x11\x22')
    (tree / 'code.exe').write_bytes((b'\xe8\x00\x01\x00\x00' + rng.randbytes(154)) * 789)
    print('Mixed files, all levels, filtering, encryption and legacy interoperability')
    for lv in range(1, 6):
        archive, stats = encode(tree, 'mix' + str(lv), lv)
        check(call('probe', archive).strip() == b'ZPG1', 'magic')
        verify(tree, archive)
        legacy = folder / ('old%d.zp' % lv)
        compatible = folder / ('compat%d.zp' % lv)
        call('c', tree, legacy, 4, lv, exe=old)
        call('c', tree, compatible, 4, lv)
        check(sha(legacy) == sha(compatible), 'legacy bitstream L' + str(lv))
        verify(tree, legacy)
        verify(tree, compatible, exe=old)
    call('probe', archive, fail=True, exe=old)
    enc, _ = encode(tree, 'enc', pw='test-only-password')
    check(call('probe', enc).strip() == b'ZPK3', 'encrypted')
    call('test', enc, fail=True, pw='invalid')
    verify(tree, enc, pw='test-only-password')

    print('Sparse modular differences, wraparound, irregular records and partial tails')
    for i, (fmt, step, tail) in enumerate([('Q', 0xffffffe11111111, 7),
                                          ('Q', -86400001, 5), ('I', 0x1600001, 1),
                                          ('Q', 0, 3), ('Q', 1_000_000, 0)]):
        mask = (1 << (8 * struct.calcsize(fmt))) - 1
        data = bytearray()
        for k in range(148787):
            x = (mask - 4 + step * (k + k // 1333)) & mask
            data.extend(struct.pack('<' + fmt, x))
        data.extend(rng.randbytes(tail))
        src = folder / ('序列-%d.raw' % i)
        src.write_bytes(data)
        arch, stats = encode(src, 'seq%d' % i)
        check(stats['predict_blocks'] > 0, 'missed predictable input %d' % i)
        verify(src, arch)
        ref, _ = encode(src, 'cpu%d' % i, flags=['--cpu-pipeline'])
        check(arch.read_bytes() == ref.read_bytes(), 'CPU and GPU sparse bytes')
    enc, _ = encode(src, 'delta_encrypted', pw='delta-pass')
    verify(src, enc, pw='delta-pass')
    row = folder / 'stride.raw'
    row.write_bytes(b''.join(struct.pack('<III', k, k*7, 999) for k in range(124315)) + b'end')
    a, stats = encode(row, 'stride')
    check(stats['predict_blocks'] > 0, 'record model')
    verify(row, a)
    many = folder / 'many.raw'
    many.write_bytes((rng.randbytes(256)*65536) + b'ab')
    a, stats = encode(many, 'multi')
    check(stats['predict_blocks'] >= 2, 'block boundaries')
    verify(many, a)

    print('Random input, many slots, deterministic output, dense residuals')
    noise = folder / 'noise.bin'
    noise.write_bytes(rng.randbytes(13 * (1 << 20) + 59))
    a, stats = encode(noise, 'rnd', 1, nt=2)
    check(stats['raw_fast'] > 0, 'random bypass')
    verify(noise, a)
    b, _ = encode(noise, 'rnd2', 1, nt=1)
    check(sha(a) == sha(b), 'non-deterministic store mode')
    dense = folder / 'dense.bin'
    dense.write_bytes((b'\0' * 600000) + rng.randbytes(8000) + b'\0' * 330000)
    a, _ = encode(dense, 'dense')
    verify(dense, a)
    text = folder / 'words.txt'
    text.write_bytes(b''.join(rng.choice([b'fish ', b'drive ', b'home ', b'window ', b'light ', b'list ',
                                         b'plant ', b'work ', b'time ', b'cat ', b'ship ', b'road '])
                              for _ in range(155000)))
    bwt, _ = encode(text, 'bwt2')
    check(bwt.read_bytes()[12:16] == b'ZBW2', 'adaptive BWT selection')
    verify(text, bwt)
    second, _ = encode(text, 'bwt2_again', nt=1)
    check(sha(second) == sha(bwt), 'deterministic BWT output')
    no_bwt, _ = encode(text, 'disable_bwt', flags=accelerate + ['--no-bwt'])
    check(no_bwt.read_bytes()[12:16] != b'ZBW2', 'disabled BWT')
    verify(text, no_bwt)

    print('Failure handling, CPU fallback, strict device requirement and protected targets')
    bad = folder / 'bad.zpg'
    for archive in (arch, bwt, enc):
        original = archive.read_bytes()
        key = 'delta-pass' if archive == enc else None
        for i in (0, len(original)//2, len(original)-1):
            data = bytearray(original)
            data[i] ^= 4
            bad.write_bytes(data)
            call('test', bad, fail=True, pw=key)
            call('d', bad, folder / 'bad-out', fail=True, pw=key)
            check(not (folder / 'bad-out').exists(), 'partial decode')
        for end in (1, 7, len(original)-1):
            bad.write_bytes(original[:end])
            call('test', bad, fail=True, pw=key)
    protected = folder / 'protected.zpg'
    protected.write_bytes(b'keep')
    call('c', row, protected, '--gpu-required', '--adapter', 987654, '-y', fail=True)
    check(protected.read_bytes() == b'keep', 'preserve existing file on device failure')
    fallback, stats = encode(row, 'fallback', flags=['--gpu', '--adapter', 987654])
    check(stats['gpu_delta'] == stats['gpu_links'] == 0, 'no silent GPU success')
    verify(row, fallback)
    for options in (['--adapter', 0], ['--adapter', -1, '--gpu'], ['--gpu', '--cpu-pipeline']):
        call('c', row, folder / 'no.zpg', *options, fail=True)
    orig = row.read_bytes()
    call('c', row, row, '--gpu', '-y', fail=True)
    check(row.read_bytes() == orig, 'source overwrite')
    check(not list(folder.glob('*.zfuse-tmp-*')), 'temporary files left after failure')
    for k in [0, 1, 7, 20, 41, 64, 255, 4096, 8193, 65536]:
        tiny = folder / ('tiny-%d' % k)
        tiny.write_bytes(rng.randbytes(k))
        a, _ = encode(tiny, 'auto%d' % k, flags=['--gpu'])
        verify(tiny, a)
    print('PASS', count, 'assertions')
