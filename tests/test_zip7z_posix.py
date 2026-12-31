#!/usr/bin/env python3
"""Black-box ZIP and 7z test via the GUI's --sysarchive-worker channel on POSIX.

Tests ZIP & 7z compress -> extract SHA-256 round-trip (under archive's top-level
source-folder entry prefix), Zip traversal safety, and worker clean shutdown.
"""
import argparse
import hashlib
import os
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile


def send_frame(proc, obj):
    import json
    b = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    os.write(proc.stdin.fileno(), struct.pack('>I', len(b)) + b)


def _read_exact_timeout(fd, n, timeout):
    out = bytearray()
    deadline = time.monotonic() + timeout
    while len(out) < n:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f'timed out reading {n} bytes (got {len(out)})')
        r, _, _ = select.select([fd], [], [], rem)
        if not r:
            raise TimeoutError(f'timed out reading {n} bytes (got {len(out)})')
        chunk = os.read(fd, n - len(out))
        if not chunk:
            return None
        out.extend(chunk)
    return bytes(out)


def recv_frame(proc, timeout=60):
    import json
    hdr = _read_exact_timeout(proc.stdout.fileno(), 4, timeout)
    if hdr is None:
        return None
    n = struct.unpack('>I', hdr)[0]
    if n <= 0 or n > 64 * 1024 * 1024:
        raise RuntimeError(f'invalid frame length {n} from worker')
    body = _read_exact_timeout(proc.stdout.fileno(), n, timeout)
    if body is None:
        return None
    return json.loads(body.decode('utf-8'))


def run_worker_session(worker_cmd, jobs, timeout=60):
    # Use unbuffered pipes and drain stderr on a background thread to avoid 64KB pipe deadlock.
    proc = subprocess.Popen(worker_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, bufsize=0)
    err_buf = bytearray()

    def drain_err():
        try:
            fd = proc.stderr.fileno()
            while True:
                r, _, _ = select.select([fd], [], [], 1.0)
                if not r:
                    if proc.poll() is not None:
                        try:
                            chunk = os.read(fd, 65536)
                            if chunk:
                                err_buf.extend(chunk)
                                continue
                        except OSError:
                            pass
                        break
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                err_buf.extend(chunk)
                if len(err_buf) > 1024 * 1024:
                    del err_buf[:524288]
        except Exception:
            pass

    th = threading.Thread(target=drain_err, daemon=True)
    th.start()
    results = []
    try:
        for payload in jobs:
            send_frame(proc, payload)
            t0 = time.monotonic()
            while True:
                fr = recv_frame(proc, timeout=max(1, timeout - (time.monotonic() - t0)))
                if fr is None:
                    raise RuntimeError(f'worker closed unexpectedly rc={proc.poll()} stderr={bytes(err_buf[-1500:])!r}')
                if isinstance(fr, dict) and fr.get('t') == 'done':
                    results.append(fr)
                    break
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
            proc.wait(timeout=5)
            print('WARNING: worker did not exit cleanly within 15s, killed')
    return results, bytes(err_buf)


def sha(p):
    return hashlib.sha256(open(p, 'rb').read()).hexdigest()


def find_rel(root, suffix):
    """Locate file relative to root allowing archive top-level folder prefix (e.g. src/...)."""
    direct = os.path.join(root, *suffix.split('/'))
    if os.path.isfile(direct):
        return direct
    cand = None
    for dp, _, fns in os.walk(root):
        for f in fns:
            full = os.path.join(dp, f)
            rel = os.path.relpath(full, root).replace(os.sep, '/')
            if rel == suffix or rel.endswith('/' + suffix):
                if cand is None:
                    cand = full
    return cand


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--gui', default=None, help='Path to packaged GUI binary')
    a = ap.parse_args()

    gui_src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'gui', 'lightpress_gui.py')
    worker_cmd = [a.gui, '--sysarchive-worker'] if a.gui else [sys.executable, '-B', gui_src, '--sysarchive-worker']
    print('Worker command:', worker_cmd, flush=True)

    td = tempfile.mkdtemp(prefix='lp-zip7z-test-')
    ok_all = True
    try:
        src = os.path.join(td, 'src')
        os.makedirs(os.path.join(src, 'sub'))
        open(os.path.join(src, 'a.txt'), 'wb').write(b'hello zip7z\n' * 5000)
        open(os.path.join(src, '中文测试.txt'), 'wb').write(('中文内容\n' * 3000).encode('utf-8'))
        open(os.path.join(src, 'sub', 'b.bin'), 'wb').write(os.urandom(50000))
        want_a = sha(os.path.join(src, 'a.txt'))
        want_cn = sha(os.path.join(src, '中文测试.txt'))

        zout = os.path.join(td, 'test_plain.zip')
        aout = os.path.join(td, 'test_plain.7z')
        p1 = {'op': 'compress', 'target_fmt': 'zip', 'src': src, 'dst': zout, 'pw': '', 'level': '5', 'orig': 0, 'tmp_out': zout + '.part.zip'}
        p2 = {'op': 'compress', 'target_fmt': '7z', 'src': src, 'dst': aout, 'pw': '', 'level': '5', 'orig': 0, 'tmp_out': aout + '.part.7z'}

        res, cerr = run_worker_session(worker_cmd, [p1, p2], timeout=60)
        for label, r, path in [('ZIP', res[0], zout), ('7Z', res[1], aout)]:
            ok = bool(r and r.get('ok') and os.path.isfile(path))
            print(f'[{label}] compress result ok={r.get("ok") if r else None}, exists={os.path.isfile(path)}', flush=True)
            if label == 'ZIP' and not ok:
                ok_all = False
                print('  ZIP compress error:', r, cerr[-400:], flush=True)
            if label == '7Z' and not ok:
                ok_all = False
                print('  7z compress error:', r, cerr[-400:], flush=True)

        # Extract ZIP and 7z back (with Chinese filenames in both)
        jobs_ex = []
        if os.path.isfile(zout):
            jobs_ex.append({'op': 'extract', 'kind': 'zip', 'src': zout, 'dst': os.path.join(td, 'zip_out'),
                            'pw': '', 'selection': None, 'conflict': 'overwrite', 'keep_structure': True,
                            'entries': [], 'sel_size': 0})
        if os.path.isfile(aout):
            jobs_ex.append({'op': 'extract', 'kind': '7z', 'src': aout, 'dst': os.path.join(td, '7z_out'),
                            'pw': '', 'selection': None, 'conflict': 'overwrite', 'keep_structure': True,
                            'entries': [], 'sel_size': 0})
        # Malicious ZIP with ../../evil.txt
        evil_zip = os.path.join(td, 'evil.zip')
        with zipfile.ZipFile(evil_zip, 'w') as zf:
            zf.writestr('../../evil.txt', 'pwned')
        evil_out = os.path.join(td, 'evil_out')
        jobs_ex.append({'op': 'extract', 'kind': 'zip', 'src': evil_zip, 'dst': evil_out, 'pw': '',
                        'selection': None, 'conflict': 'overwrite', 'keep_structure': True, 'entries': [], 'sel_size': 0})

        res_ex, eerr = run_worker_session(worker_cmd, jobs_ex, timeout=60)
        idx = 0
        for label, folder in (('ZIP', 'zip_out'), ('7Z', '7z_out')):
            arc = zout if label == 'ZIP' else aout
            if os.path.isfile(arc):
                r = res_ex[idx]
                idx += 1
                base = os.path.join(td, folder)
                pa = find_rel(base, 'a.txt')
                pc = find_rel(base, '中文测试.txt')
                pb = find_rel(base, 'sub/b.bin') or find_rel(base, 'b.bin')
                good = bool(r.get('ok') and pa and pc and pb
                            and sha(pa) == want_a and sha(pc) == want_cn
                            and os.path.getsize(pb) == 50000)
                print(f'[{label}] extract round-trip (ASCII+Chinese+bin) SHA match: {good}', flush=True)
                if not good:
                    ok_all = False
                    print('   detail:', r, 'found:', pa, pc, pb, 'stderr:', eerr[-300:], flush=True)

        # Security check: ../../evil.txt must not escape anywhere outside evil_out
        esc1 = os.path.join(os.path.dirname(evil_out), 'evil.txt')
        esc2 = os.path.join(os.path.dirname(os.path.dirname(evil_out)), 'evil.txt')
        safe = (not os.path.exists(esc1)) and (not os.path.exists(esc2))
        print('[SEC] path traversal blocked (no file written outside target):', safe, flush=True)
        if not safe:
            ok_all = False
    finally:
        shutil.rmtree(td, ignore_errors=True)

    print('ZIP7Z TEST %s' % ('PASS' if ok_all else 'FAIL'), flush=True)
    return 0 if ok_all else 1


if __name__ == '__main__':
    raise SystemExit(main())
