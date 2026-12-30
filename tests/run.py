"""Time a complete corpus archive in a fresh process. Never feed subsets.

Logs are written to the system temp directory (never into the project build/ folder),
and GPU model strings are not written to log files.
"""
from pathlib import Path
import argparse, json, hashlib, subprocess, time, os, tempfile

ROOT = Path(__file__).resolve().parent.parent


def sha(p):
    with open(p, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def inventory(p):
    return {f.relative_to(p).as_posix(): [f.stat().st_size, sha(f)] if f.is_file() else None for f in p.rglob('*')}


def run(exe, args, detail=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('ZFUSE_', 'LIGHTPRESS_', 'ZBWT'))}
    if detail:
        env['ZFUSE_BWT_LOG'] = '1'
    cmd = [str(exe.resolve()), *map(str, args), '--json']
    start = time.perf_counter()
    q = subprocess.run(cmd, env=env, capture_output=True, timeout=1200)
    dt = time.perf_counter() - start
    if q.returncode != 0:
        raise RuntimeError((q.returncode, q.stderr[-1200:], q.stdout[-400:]))
    job = json.loads(q.stdout.splitlines()[-1])
    if job['status'] != 'ok' or job['event'] != 'finish':
        raise ValueError(job)
    stderr_text = '\n'.join(ln for ln in q.stderr.decode('utf8', 'replace').splitlines() if not ln.startswith('ACCEL device='))
    return dt, job, stderr_text


def main():
    p = argparse.ArgumentParser()
    p.add_argument('source', type=Path)
    p.add_argument('--exe', type=Path, default=ROOT / 'build' / 'zfuse-core.exe')
    p.add_argument('--cpu', action='store_true')
    p.add_argument('--level', default=5, type=int)
    p.add_argument('--threads', default=24, type=int)
    p.add_argument('--details', action='store_true')
    p.add_argument('--timing-only', action='store_true')
    p.add_argument('--tag', default='run')
    a = p.parse_args()
    s = a.source.resolve()
    expected = json.loads((ROOT / 'reports' / 'silesia-sha256.json').read_text(encoding='utf-8'))
    assert len(expected) == 12 and inventory(s) == expected
    log_dir = Path(tempfile.gettempdir()) / 'lightpress-bench-logs'
    log_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='lightpress-run-') as t:
        dest = Path(t) / 'a.zpg'
        d = Path(t) / 'output'
        dt, m, msg = run(a.exe, ['c', s, dest, a.threads, a.level, '--cpu-pipeline' if a.cpu else '--gpu-required'], a.details)
        assert m['bytes_out'] == dest.stat().st_size and m['bytes_in'] == 211938580
        if not a.cpu:
            assert m['gpu_fallback'] == 0 and sum(m.get(k, 0) for k in ('gpu_links', 'gpu_delta', 'gpu_tiles')) > 0
        line = f"{a.tag}: {dt:.4f} s / {m['bytes_out']:,} B / {m['bytes_in']/m['bytes_out']:.5f}x / gpu_io {m['gpu_io_s']:.4f}s / {m['threads']} threads"
        print(line, flush=True)
        if a.details:
            (log_dir / (a.tag + '.log')).write_text(msg, encoding='utf-8')
        if not a.timing_only:
            sec, info, _ = run(a.exe, ['d', dest, d, a.threads])
            assert info['restored_bytes'] == 211938580 and inventory(d) == expected
            line += f' / decoded {sec:.4f} s 12 SHA256 OK'
            print(line, flush=True)
        with (log_dir / 'perf.log').open('a', encoding='utf-8') as f:
            print(line, file=f)
        print('Logs directory (outside project):', log_dir)


if __name__ == '__main__':
    main()
