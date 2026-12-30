"""End-to-end comparison with complete extraction, inventory and SHA-256 verification.
Run python bench_gpu.py --help for options. No network, dictionaries or prior archives.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as src:
        for chunk in iter(lambda: src.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def inventory(src):
    if src.is_file():
        return {src.name: [src.stat().st_size, sha(src)]}
    if not src.is_dir():
        raise FileNotFoundError(src)
    result = {}
    def fail(e):
        raise e
    for folder, dirs, files in os.walk(src, onerror=fail):
        for name in dirs + files:
            p = Path(folder) / name
            if p.is_symlink() or getattr(p, 'is_junction', lambda: False)():
                raise ValueError('reparse point: ' + str(p))
            result[p.relative_to(src).as_posix()] = [p.stat().st_size, sha(p)] if p.is_file() else None
    return result


def run(exe, args):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('ZFUSE_', 'LIGHTPRESS_', 'ZBWT'))}
    cmd = [str(exe), *map(str, args), '--json']
    t0 = time.perf_counter()
    p = subprocess.run(cmd, env=env, capture_output=True, timeout=3600, stdin=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    wall = time.perf_counter() - t0
    if p.returncode:
        raise RuntimeError((p.returncode, p.stderr[-1500:]))
    finish = json.loads(p.stdout.splitlines()[-1])
    if finish.get('status') != 'ok' or finish.get('event') != 'finish':
        raise RuntimeError(finish)
    return wall, finish, p.stderr.decode('utf-8', errors='replace')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    root_dir = Path(__file__).resolve().parent.parent
    p.add_argument('--base', default=None, type=Path, help='baseline executable path')
    p.add_argument('--new', default=root_dir / 'build' / 'zfuse-core.exe', type=Path)
    p.add_argument('--rounds', type=int, default=3)
    p.add_argument('--level', type=int, choices=range(1, 6), default=5)
    p.add_argument('--threads', type=int, choices=range(1, 25), default=24)
    p.add_argument('--output', required=True, type=Path, help='new JSON file outside input')
    p.add_argument('--work', type=Path, default=Path(tempfile.gettempdir()) / 'lightpress-bench-work')
    p.add_argument('--adapter', type=int)
    p.add_argument('--skip-cpu', action='store_true', help='omit enhanced CPU control')
    p.add_argument('--reuse-base', type=Path,
                   help='previous full run for the identical input, original executable and options')
    p.add_argument('--assert-100x', action='store_true', help='fail unless BOTH multipliers reach 100')
    a = p.parse_args()
    if a.base is None:
        p.error('请用 --base 指定基线对照引擎路径')
    src = a.source.resolve(strict=True)
    out = a.output.resolve()
    work = a.work.resolve()
    if a.rounds < 1 or out.exists() or src in work.parents or work == src or src in out.parents:
        p.error('require positive rounds, fresh output and a work directory outside input')
    work.mkdir(parents=True, exist_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    manifest = inventory(src)
    n = sum(v[0] for v in manifest.values() if v)
    if not n:
        p.error('empty corpus')
    base, new = a.base.resolve(strict=True), a.new.resolve(strict=True)
    settings = {
        'GPU': (new, ['--gpu-required'] + (['--adapter', a.adapter] if a.adapter is not None else [])),
        'legacy': (base, []),
    }
    if not a.skip_cpu:
        settings['CPU'] = (new, ['--cpu-pipeline'])
    result = dict(corpus=src.name, input_bytes=n, manifest=manifest, level=a.level, threads=a.threads,
                  program_sha256={'legacy': sha(base), 'new': sha(new)}, trials=[])
    tags = list(settings)
    if a.reuse_base is not None:
        previous = json.loads(a.reuse_base.read_text(encoding='utf-8'))
        if (previous.get('legacy_control') or previous.get('manifest') != manifest
                or previous.get('input_bytes') != n or previous.get('level') != a.level
                or previous.get('threads') != a.threads
                or previous.get('program_sha256', {}).get('legacy') != sha(base)):
            p.error('reference must be a full run with the same input, options and legacy executable')
        baseline = [t for t in previous['trials'] if t['mode'] == 'legacy']
        if (len(baseline) != a.rounds or not all(t.get('sha256_ok') and t['compress_s'] > 0
                                              and t['engine']['bytes_in'] == n
                                              and t['engine']['bytes_out'] == t['bytes']
                                              for t in baseline)):
            p.error('incomplete or unverified base control')
        result['legacy_control'] = dict(source=a.reuse_base.name, sha256=sha(a.reuse_base))
        result['trials'].extend(baseline)
        tags.remove('legacy')
        print('Reusing measured legacy trials:', [t['compress_s'] for t in baseline])
    print(src.name, n, 'L' + str(a.level), flush=True)
    for r in range(a.rounds):
        # Rotate which implementation goes first. Include process launch, device
        # setup, all transfers, I/O and shutdown. Verification is outside timing.
        start = r % len(tags)
        for key in tags[start:] + tags[:start]:
            exe, flags = settings[key]
            with tempfile.TemporaryDirectory(prefix='ab-', dir=work) as tmp:
                archive = Path(tmp) / 'a.zp'
                dest = Path(tmp) / 'restored'
                t, finish, messages = run(exe, ['c', src, archive, a.threads, a.level, *flags])
                size = archive.stat().st_size
                if not size or finish['bytes_out'] != size or finish['bytes_in'] != n:
                    raise RuntimeError('invalid byte counts')
                if key == 'GPU' and (finish.get('gpu_delta', 0) + finish.get('gpu_links', 0) <= 0
                                     or finish.get('gpu_fallback') != 0):
                    raise RuntimeError('GPU execution not confirmed')
                d, decoded, _ = run(exe, ['d', archive, dest, a.threads])
                if decoded.get('restored_bytes') != n or inventory(dest) != manifest:
                    raise RuntimeError('round trip mismatch')
                row = dict(round=r + 1, mode=key, bytes=size, ratio=n / size, compress_s=t,
                           MiB_s=n / (1 << 20) / t, extract_s=d, sha256_ok=True,
                           archive_sha256=sha(archive), engine=finish)
                device = re.search(r'ACCEL device=(.*?) links=', messages)
                if device:
                    row['device'] = 'CPU' if key == 'CPU' else 'GPU (DirectCompute)'
                result['trials'].append(row)
                print(f'{r+1} {key} {size} B {n/size:.5f}x {t:.6f}s  decode {d:.4f}s SHA-256 OK', flush=True)
    summary = result['summary'] = {}
    for tag in settings:
        rows = [t for t in result['trials'] if t['mode'] == tag]
        if len({t['archive_sha256'] for t in rows}) != 1:
            raise RuntimeError('non-deterministic output: ' + tag)
        summary[tag] = {k: statistics.median(t[k] for t in rows)
                        for k in ('bytes', 'ratio', 'compress_s', 'MiB_s', 'extract_s')}
    speed = summary['legacy']['compress_s'] / summary['GPU']['compress_s']
    ratio = summary['legacy']['bytes'] / summary['GPU']['bytes']
    result.update(speed_gain=speed, ratio_gain=ratio, both_100x=min(speed, ratio) >= 100)
    with out.open('x', encoding='utf-8') as f:
        json.dump(result, f, indent=2, ensure_ascii=False)
    print(f'Median speed {speed:.4f}x, ratio {ratio:.4f}x, both >=100: {result["both_100x"]}')
    if a.assert_100x and not result['both_100x']:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
